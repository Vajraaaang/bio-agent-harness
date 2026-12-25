"""Installed operator CLI and compact, content-only study tools."""

import argparse
import asyncio
import json
import shutil
import sys
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field, ValidationError

from ..cas import intake, tree_names
from ..guardrails.units import Observation, Roster
from ..ledger import Ledger
from ..models import (
    Answer,
    Artifact,
    Digest,
    Governance,
    JobSpec,
    Model,
    Mutation,
    PatchMetadata,
    Refusal,
    Study,
    Text,
    canonical,
    require,
)
from ..runner import jobs, methods
from .reads import Body, History, InspectDataset, ReadArtifact, Summary, Tool, artifact_info
from .reports import Fact, SubmitReport, export_report

if TYPE_CHECKING:
    from mcp import types

type RecordID = Annotated[Text, Field(max_length=128)]
type Contrast = list[float] | dict[str, float]
type Provenance = Literal["verified_raw", "declared_raw", "expected_counts"]


class CheckDesign(Tool):
    """Audit formula, unit replication, confounding and contrast estimability before fitting."""

    formula: Text
    data: dict[Text, list[str | int | float]]
    contrast: Contrast
    unit: Text = "unit"
    arm: Text = "arm"
    drop_incomplete: bool = False

    def execute(self, ledger: Ledger) -> Body:
        from ..guardrails.design import check_design

        return check_design(**self.model_dump())


class CheckCounts(Tool):
    """Audit a registered matrix. Map filenames (including sidecars) to CAS digests."""

    inputs: dict[Text, Digest]
    matrix: Text
    provenance: Provenance
    layer: Text = "X"

    def execute(self, ledger: Ledger) -> Body:
        from ..guardrails.counts import check_counts

        tree_names(sorted(self.inputs))
        require(self.matrix in self.inputs, "UNKNOWN_MATRIX")
        with ledger.read() as db:
            info = artifact_info(db, self.inputs[self.matrix])
        with TemporaryDirectory(dir=ledger.root) as tmp:
            for name, digest in self.inputs.items():
                target = Path(tmp) / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with ledger.open_artifact(digest) as source, target.open("xb") as dest:
                    shutil.copyfileobj(source, dest)
            counts = check_counts(
                Path(tmp) / self.matrix,
                provenance=self.provenance,
                layer=self.layer,
                metadata=json.loads(info["metadata_json"]),
            )
        return {
            "audit": counts.audit.model_dump(),
            "n_observations": len(counts.observations),
            "n_features": len(counts.features),
            "observations": counts.observations[:10],
            "features": counts.features[:10],
        }


class Execution(Model):
    inputs: dict[Text, Digest]
    isolation: Literal["oci", "process_only"] = "oci"
    image: Text | None = Field(
        default=None, description="Digest-pinned local image, required for OCI."
    )


class RunCode(Execution, Tool):
    """Queue exploratory Python or R. Read RNA_INPUTS, write in cwd. Never citable."""

    idempotency_key: Text
    inputs: dict[Text, Digest] = Field(default_factory=dict)
    script: Text
    language: Literal["python", "R"] = "python"
    exposures: list[Text] = Field(default_factory=list)

    def execute(self, ledger: Ledger) -> Body:
        spec = methods.run_code(
            self.script,
            language=self.language,
            inputs=self.inputs,
            exposures=tuple(self.exposures),
            isolation=self.isolation,
            image=self.image,
        )
        return {"run_id": jobs.submit(ledger, spec, idempotency_key=self.idempotency_key)}


class MatrixJob(Execution):
    matrix: Text
    observations: list[Observation]
    metadata_node: Text
    layer: Text = "X"


class Aggregate(MatrixJob, Tool):
    """Queue governed aggregation of pre-annotated cells against a recovery roster."""

    idempotency_key: Text
    roster: Roster
    provenance: Literal["verified_raw", "declared_raw"]
    barcode_library: Text | None = None

    def execute(self, ledger: Ledger) -> Body:
        spec = methods.aggregate_pseudobulk(**{k: v for k, v in self if k != "idempotency_key"})
        return {"run_id": jobs.submit(ledger, spec, idempotency_key=self.idempotency_key)}


class DEPlan(MatrixJob):
    aggregation_run_id: Text | None = Field(
        default=None,
        description="Select the pseudobulk run that produced this matrix when multiple runs share its digest.",
    )
    provenance: Provenance
    formula: Text
    contrast: Contrast
    method: Text = "pydeseq2"
    test: Text = "auto"
    min_mean: Annotated[float, Field(ge=0)] = 0.0
    covariates: dict[Text, dict[Text, str | float]] = Field(default_factory=dict)

    def spec(self) -> JobSpec:
        return methods.run_de(**{k: v for k, v in self if k in DEPlan.model_fields})


class RunDE(DEPlan, Tool):
    """Queue governed DE. For confirmation, repeat the frozen plan with its freeze_id."""

    idempotency_key: Text
    freeze_id: RecordID | None = None

    def execute(self, ledger: Ledger) -> Body:
        return {
            "run_id": jobs.submit(
                ledger, self.spec(), freeze_id=self.freeze_id, idempotency_key=self.idempotency_key
            )
        }


class Freeze(Fact):
    """Pre-register the exact DE plan, matrix universe, filter and decision criteria."""

    freeze_id: RecordID
    plan: DEPlan
    criteria: Text

    def execute(self, ledger: Ledger) -> Body:
        spec = self.plan.spec()
        require(self.plan.matrix in spec.inputs, "UNKNOWN_MATRIX")
        plan = self.plan.model_dump(mode="json")
        if self.plan.aggregation_run_id is None:
            # Keep pre-selection freeze retries identical to the original request.
            del plan["aggregation_run_id"]
        record = Governance(
            record_id=self.freeze_id,
            kind="freeze",
            spec={
                "spec_digest": jobs.spec_digest(spec),
                "plan": plan,
                "criteria": self.criteria,
            },
        )
        return {"seq": self.commit(ledger, record), "freeze_id": self.freeze_id}


class RequestDecision(Fact):
    """Escalate an ambiguity to the researcher. Only the operator CLI can answer."""

    escalation_id: RecordID
    text: Text

    def execute(self, ledger: Ledger) -> Body:
        record = Governance(
            record_id=self.escalation_id, kind="escalation", spec={"text": self.text}
        )
        return {
            "requested_at_rev": self.commit(ledger, record),
            "escalation_id": self.escalation_id,
        }


def _job(row: Body) -> Body:
    result = {
        k: row[k]
        for k in (
            "run_id",
            "lane",
            "method",
            "isolation",
            "status",
            "failure_reason",
            "freeze_id",
            "spec_digest",
        )
    }
    result["usage"] = json.loads(row["usage_json"] or "{}")
    if row["status"] in ("succeeded", "abstained"):
        result["output_digest"] = row["output_digest"]
    outputs = json.loads(row["env_provenance_json"] or "{}").get("outputs", {})
    result["logs"] = {k: outputs[k] for k in ("stdout", "stderr") if k in outputs}
    return result


class JobStatus(Tool):
    """Inspect an attempt and detect lost supervisors. Use output_digest for artifact reads."""

    run_id: Text

    def execute(self, ledger: Ledger) -> Body:
        return _job(jobs.status(ledger, self.run_id))


class JobWait(JobStatus):
    """Wait briefly, returning the current state on timeout."""

    timeout: Annotated[float, Field(ge=0, le=30)] = 10.0

    def execute(self, ledger: Ledger) -> Body:
        try:
            return _job(jobs.wait(ledger, self.run_id, self.timeout))
        except TimeoutError:
            return super().execute(ledger)


class JobCancel(JobStatus):
    """Cancel outstanding work without deleting the attempt or its spend."""

    def execute(self, ledger: Ledger) -> Body:
        return _job(jobs.cancel(ledger, self.run_id))


TOOLS: dict[str, type[Tool]] = {
    "summary": Summary,
    "history": History,
    "read_artifact": ReadArtifact,
    "inspect_dataset": InspectDataset,
    "run_code": RunCode,
    "check_counts": CheckCounts,
    "aggregate_pseudobulk": Aggregate,
    "check_design": CheckDesign,
    "run_de": RunDE,
    "job_status": JobStatus,
    "job_wait": JobWait,
    "job_cancel": JobCancel,
    "freeze_confirmatory": Freeze,
    "request_decision": RequestDecision,
    "submit_report": SubmitReport,
}


def _json(body: Body) -> str:
    return json.dumps(
        {**body, "clinical_release_allowed": False}, separators=(",", ":"), allow_nan=False
    )


def _error(exc: Exception) -> Body:
    if isinstance(exc, Refusal):
        return {"ok": False, "reason": str(exc)[:256]}
    if isinstance(exc, ValidationError):
        # JobSpec's model validator has no field location. Surface the
        # actionable refusal without echoing Pydantic input or exception text.
        errors = exc.errors(include_input=False, include_url=False)[:5]
        cause = errors[0].get("ctx", {}).get("error") if errors else None
        if isinstance(cause, Refusal) and str(cause) == "IMAGE_DIGEST_REQUIRED":
            return {"ok": False, "reason": "IMAGE_DIGEST_REQUIRED", "fields": [["image"]]}
        return {
            "ok": False,
            "reason": "INVALID_TOOL_OR_ARGUMENTS",
            "fields": [list(e["loc"]) for e in errors],
            "issues": [e["type"] for e in errors],
        }
    return {"ok": False, "reason": type(exc).__name__}


def call_tool(
    ledger: Ledger, name: str, arguments: Body, *, allow_process_only: bool = False
) -> "types.CallToolResult":
    from mcp import types

    try:
        model = TOOLS.get(name)
        if model is None:
            raise Refusal("INVALID_TOOL_OR_ARGUMENTS")
        # Strict JSON mode admits JSON arrays for immutable tuple fields.
        request = model.model_validate_json(canonical(arguments))
        # Arbitrary same-user code can invoke the operator CLI itself. Only
        # the launching researcher may opt in to that weaker boundary.
        if isinstance(request, RunCode) and request.isolation == "process_only":
            require(allow_process_only, "PROCESS_ONLY_REQUIRES_TRUSTED_HOST")
        body = request.execute(ledger)
        text = _json({"ok": True, **body})
        require(len(text) <= 64 * 1024, "REDUCE_PAGE_OR_PROJECT_COLUMNS")
        failed = False
    except Exception as exc:  # noqa: BLE001 - keep transport errors finite and private
        text = _json(_error(exc))
        failed = True
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], isError=failed)


async def serve(ledger: Ledger, allow_process_only: bool = False) -> None:
    from mcp import types
    from mcp.server import Server
    from mcp.server.stdio import stdio_server

    server = Server("rna-harness")

    @server.list_tools()  # type: ignore[untyped-decorator,no-untyped-call]
    async def list_tools() -> list[types.Tool]:
        return [
            types.Tool(name=name, description=model.__doc__, inputSchema=model.model_json_schema())
            for name, model in TOOLS.items()
        ]

    @server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]
    async def dispatch(name: str, arguments: Body) -> types.CallToolResult:
        return await asyncio.to_thread(
            call_tool, ledger, name, arguments, allow_process_only=allow_process_only
        )

    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rna-harness", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, fields in (
        ("init", ("study-id", "objective")),
        ("mcp", ()),
        ("answer", ("escalation-id", "text", "actor")),
        ("patch-metadata", ("node-id", "file", "reason", "actor")),
        ("reconcile", ("run-id",)),
        ("verify-ledger", ()),
        ("export-report", ("report-id", "out")),
    ):
        cmd = commands.add_parser(name)
        cmd.add_argument("--root", type=Path, required=True)
        for field in fields:
            cmd.add_argument("--" + field, required=True)
        if name == "mcp":
            cmd.add_argument(
                "--allow-process-only",
                action="store_true",
                help="Trust exploratory scripts with host user access (no filesystem or network isolation).",
            )
        if name == "answer":
            cmd.add_argument("--requested-at-rev", type=int)
        if name in ("answer", "patch-metadata"):
            cmd.add_argument("--expected-rev", type=int, required=True)
            cmd.add_argument("--idempotency-key", required=True)
        if name == "reconcile":
            cmd.add_argument("--decision", choices=("mark_failed", "retry"), required=True)
    return parser


def _operator(ledger: Ledger, args: argparse.Namespace) -> Body:
    change: Answer | PatchMetadata
    branch = "main"
    if args.command == "answer":
        with ledger.read() as db:
            row = db.execute(
                """SELECT requested_at_rev,branch FROM governance_records
                WHERE record_id=? AND kind='escalation'""",
                (args.escalation_id,),
            ).fetchone()
        require(row, "INVALID_RESPONSE")
        requested = args.requested_at_rev if args.requested_at_rev is not None else row[0]
        branch = row[1]
        change = Answer(record_id=args.escalation_id, requested_at_rev=requested, text=args.text)
    else:
        path = Path(args.file).resolve(strict=True)
        require(path.is_file(), "INVALID_METADATA")
        with path.open("rb") as file:
            digest = file_digest(file, "sha256").hexdigest()
        size = path.stat().st_size
        intake(ledger.objects, {"metadata": (path, digest, size)})
        artifact = Artifact(
            digest=digest,
            byte_size=size,
            kind="metadata",
            media_type="application/octet-stream",
        )
        change = PatchMetadata(
            changed_node_id=args.node_id, digest=digest, reason=args.reason, artifact=artifact
        )
    seq = ledger.commit(
        Mutation(
            actor=args.actor,
            branch=branch,
            expected_rev=args.expected_rev,
            idempotency_key=args.idempotency_key,
            change=change,
        )
    )
    return {
        "seq": seq,
        "idempotency_key": args.idempotency_key,
        **({"digest": change.digest} if isinstance(change, PatchMetadata) else {}),
    }


def _cli(args: argparse.Namespace) -> Body | None:
    root = args.root.resolve()
    if args.command == "init":
        return (
            Ledger.create(root, Study(study_id=args.study_id, objective=args.objective))
            .state()
            .model_dump()
        )
    ledger = Ledger(root)
    if args.command == "mcp":
        ledger.state()
        asyncio.run(serve(ledger, args.allow_process_only))
        return None
    if args.command == "verify-ledger":
        return {"head_hash": ledger.verify_ledger()}
    if args.command == "export-report":
        return export_report(ledger, args.report_id, Path(args.out))
    if args.command == "reconcile":
        return {
            "run_id": jobs.reconcile(ledger, args.run_id, args.decision, "OPERATOR_MARKED_FAILED")
        }
    return _operator(ledger, args)


def main() -> int:
    args = _parser().parse_args()
    try:
        body = _cli(args)
        if body is not None:
            print(_json({"ok": True, **body}))
        return 0
    except Exception as exc:  # noqa: BLE001 - keep transport errors finite and private
        print(_json(_error(exc)), file=sys.stderr)
        return 1
