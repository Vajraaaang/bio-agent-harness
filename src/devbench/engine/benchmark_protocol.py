"""Prospective E4 comparison with an operator-staged, donor-disjoint calibration set."""

from __future__ import annotations

import csv
import hashlib
import inspect
import io
import math
from collections import Counter, defaultdict
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from devbench.core._files import read_bounded_file
from devbench.core._hashing import decode_receipt_json
from devbench.core.protected_partitions import PartitionVault
from devbench.engine.epistemic_graph import validate_attribution
from devbench.engine.exploratory_images import EXPLORATORY_IMAGE_ID
from devbench.engine.partition_authority import PartitionAuthority
from devbench.engine.scientific_authority import (
    _lookup,
    require_same_ledger_transaction,
    verify_frozen_plan,
)
from devbench.mcp.aim_evidence import _archive, _event
from devbench.mcp.daemon_graph_state import _seal
from devbench.platform.plugin_jobs import canonical, digest

_SHA = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")]
_LIMIT = 16_000_000
_DIRECTIONS = {
    "mae": "minimize",
    "rmse": "minimize",
    "spearman": "maximize",
    "accuracy": "maximize",
    "null_fpr": "minimize",
    "power": "maximize",
    "empirical_fdp": "minimize",
}


def _ridge_solve(matrix, rhs):
    """Cholesky solve for the regularized positive definite normal equations."""
    n = len(rhs)
    lower = [[0.0] * n for _ in rhs]
    for i in range(n):
        for j in range(i + 1):
            v = matrix[i][j] - sum(lower[i][k] * lower[j][k] for k in range(j))
            lower[i][j] = math.sqrt(v) if i == j else v / lower[j][j]
    beta = list(rhs)
    for i in range(n):
        beta[i] = (beta[i] - sum(lower[i][k] * beta[k] for k in range(i))) / lower[i][i]
    for i in reversed(range(n)):
        beta[i] = (
            beta[i] - sum(lower[k][i] * beta[k] for k in range(i + 1, n))
        ) / lower[i][i]
    return beta


def _fit_predict(rows, columns, family, binary):
    fit = [r for r in rows if r["partition"] == "fit"]
    evaluate = [r for r in rows if r["partition"] != "fit"]
    if (
        family == "nearest_neighbor"
        and len(fit) * len(evaluate) * len(columns) > 20_000_000
    ):
        raise ValueError("Nearest-neighbor fit exceeds bounded numerical work")
    sizes = Counter(r["unit_id"] for r in fit)
    w = [1.0 / (len(sizes) * sizes[r["unit_id"]]) for r in fit]
    x = [[float(r[k]) for k in columns] for r in fit]
    y = [float(r["truth"]) for r in fit]
    d = len(columns)
    center = [sum(a * b[j] for a, b in zip(w, x, strict=True)) for j in range(d)]
    scale = [
        math.sqrt(sum(a * (b[j] - center[j]) ** 2 for a, b in zip(w, x, strict=True)))
        or 1.0
        for j in range(d)
    ]
    z = [[(v - m) / s for v, m, s in zip(row, center, scale, strict=True)] for row in x]
    mean = sum(a * b for a, b in zip(w, y, strict=True))
    if family == "ridge":
        gram = [
            [
                sum(a * b[i] * b[j] for a, b in zip(w, z, strict=True))
                + (0.001 if i == j else 0.0)
                for j in range(d)
            ]
            for i in range(d)
        ]
        rhs = [
            sum(a * b[j] * (v - mean) for a, b, v in zip(w, z, y, strict=True))
            for j in range(d)
        ]
        beta = _ridge_solve(gram, rhs)
    predictions = {}
    for row in evaluate:
        test = [
            (float(row[k]) - m) / s
            for k, m, s in zip(columns, center, scale, strict=True)
        ]
        if family == "ridge":
            score = mean + sum(a * b for a, b in zip(test, beta, strict=True))
        else:
            distances = [
                sum((v - t) ** 2 for v, t in zip(b, test, strict=True)) for b in z
            ]
            nearest = min(distances)
            neighbors = [i for i, v in enumerate(distances) if v == nearest]
            score = sum(w[i] * y[i] for i in neighbors) / sum(w[i] for i in neighbors)
        predictions[row["item_id"]] = int(score >= 0.5) if binary else score
    return predictions


def _classical_source(family):
    return (
        "import csv, json, math\nfrom collections import Counter\n"
        "from pathlib import Path\n"
        + inspect.getsource(_ridge_solve)
        + "\n"
        + inspect.getsource(_fit_predict)
        + f"""
(binding,) = json.loads(Path('/inputs/bindings.json').read_bytes()).values()
params = json.loads(Path('/inputs/parameters.json').read_bytes())
with Path(binding['path']).open() as source:
    reader = csv.DictReader(source)
    reserved = ('item_id','unit_id','partition','truth')
    cols = [k for k in reader.fieldnames if k not in reserved]
    binary = params.get('output_mode') == 'binary'
    scores = _fit_predict(list(reader), cols, {family!r}, binary)
Path('/outputs/predictions.json').write_text(json.dumps(scores, allow_nan=False))
"""
    )


LINEAR_BASELINE_SOURCE = _classical_source("ridge")
NEAREST_NEIGHBOR_BASELINE_SOURCE = _classical_source("nearest_neighbor")


class _Exact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class _Origin(_Exact):
    origin: Literal["user_prespecified", "assistant_proposed", "fixture_default"]
    fact_sha256: _SHA | None = None


class _Method(_Exact):
    method_id: _Name
    method_class: Literal["classical", "complex", "deep", "scfm"]
    executable_sha256: _SHA
    parameters: dict[str, Any]
    parameter_origins: dict[str, _Origin]
    output_port: _Name = "predictions"
    item_column: _Name = "item_id"
    value_column: _Name = "prediction"
    adjust_p_values_at: Annotated[float, Field(gt=0, le=0.1)] | None = None
    input_views: dict[_Name, Literal["fit", "evaluation", "combined"]] | None = None


class _Criterion(_Exact):
    metric: _Name
    direction: Literal["maximize", "minimize"]
    threshold: float


class _Protocol(_Exact):
    protocol_id: _Name
    axis_b_class: Annotated[str, Field(pattern=r"^B([1-9]|1[0-2]|_OPEN)$")]
    evaluation_purpose: Literal[
        "method_selection", "sensitivity_check", "tier2_promotion"
    ]
    evaluation_partition: Literal["training", "null"]
    split_sha256: _SHA
    evaluator_sha256: _SHA
    candidates: Annotated[list[_Method], Field(min_length=2, max_length=32)]
    mandatory_baselines: Annotated[list[_Name], Field(min_length=1, max_length=32)]
    criteria: Annotated[list[_Criterion], Field(min_length=1, max_length=7)]
    selection_rule: Literal["lexicographic"]


class _Output(_Exact):
    run_id: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
    output_port: _Name


class _Evidence(_Exact):
    candidate_outputs: dict[str, _Output]


def _record(flow, db, event, record_id, body):
    old = _lookup(db, flow.lineage_id, record_id)
    if old is not None:
        if old["record"]["state"] != body or old["record"]["event"] != event:
            raise ValueError("The retained benchmark decision is immutable")
        return old
    from devbench.platform.adaptive_workflow import request_digest

    flow.authority._append_execution_record(
        db,
        flow.lineage_id,
        {
            "kind": "execution_event",
            "record_id": record_id,
            "event": event,
            "state": body,
            "state_sha256": request_digest(body),
        },
    )
    return _lookup(db, flow.lineage_id, record_id)


def _vault(flow, role):
    return PartitionVault(flow.ledger.path.parent / "e4-benchmark" / role)


def _table(raw, fmt):
    if fmt in {"csv", "tsv"}:
        reader = csv.DictReader(
            io.StringIO(raw.decode("utf-8")), delimiter="," if fmt == "csv" else "\t"
        )
        return reader.fieldnames or [], reader
    if fmt == "parquet":
        import pyarrow.parquet as pq

        table = pq.ParquetFile(io.BytesIO(raw))
        size = sum(
            table.metadata.row_group(i).total_byte_size
            for i in range(table.num_row_groups)
        )
        if (
            table.metadata.num_columns > 256
            or table.metadata.num_rows > 200_000
            or size > 64_000_000
        ):
            raise ValueError("Benchmark Parquet table exceeds evaluation bounds")
        return table.schema_arrow.names, (
            r
            for batch in table.iter_batches(batch_size=2048)
            for r in batch.to_pylist()
        )
    raise ValueError("Benchmark tables require CSV, TSV or Parquet")


def _check_split_units(units):
    evaluation = set(units) - {"fit", "target"}
    if "target" not in units or len(evaluation) != 1 or len(units["fit"]) < 2:
        raise ValueError(
            "Require replicated fit donors, evaluation donors and a target partition"
        )
    part = evaluation.pop()
    if (
        len(units[part]) < 2
        or units[part] & units["target"]
        or units["fit"] & (units["target"] | units[part])
    ):
        raise ValueError("Fit, evaluation and target require disjoint biological units")
    return part


def _split_rows(raw, fmt):
    columns, reader = _table(raw, fmt)
    required = {"item_id", "unit_id", "partition", "truth"}
    features = [col for col in columns if col not in required]
    if (
        not required <= set(columns)
        or not 1 <= len(features) <= 128
        or len(set(columns)) != len(columns)
    ):
        raise ValueError(
            "Expected named numerical features, IDs, truth and split columns"
        )
    streams = {k: io.StringIO() for k in ("fit", "evaluation", "target", "combined")}
    writers = {k: csv.writer(v, lineterminator="\n") for k, v in streams.items()}
    for writer in writers.values():
        writer.writerow(["item_id", "unit_id", "partition", "truth", *features])
    units: dict[str, set[str]] = defaultdict(set)
    truth, seen = {}, set()
    for row in reader:
        item, unit, part = (row[k] for k in ("item_id", "unit_id", "partition"))
        if (
            not isinstance(item, str)
            or not item
            or not isinstance(unit, str)
            or not unit
            or item in seen
            or part not in {"fit", "training", "null", "target"}
            or None in row
        ):
            raise ValueError(
                "Benchmark rows require unique items, explicit units and partition"
            )
        seen.add(item)
        units[part].add(unit)
        values = [float(row[col]) for col in features]
        value = None if part == "target" else float(row["truth"])
        if not all(math.isfinite(v) for v in values) or (
            value is not None and not math.isfinite(value)
        ):
            raise ValueError("Nonfinite benchmark features or truth")
        material = [item, unit, part, value if part == "fit" else "", *values]
        writers[part if part in ("fit", "target") else "evaluation"].writerow(material)
        if part != "target":
            writers["combined"].writerow(material)
        if part in ("training", "null"):
            truth[item] = [unit, value]
    part = _check_split_units(units)
    if len(seen) * len(features) ** 2 > 20_000_000:
        raise ValueError("Benchmark fit exceeds bounded numerical work")
    return {k: v.getvalue().encode() for k, v in streams.items()}, truth, part, units


def _require_outcome_blind_target(db, sha):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='mcp_frozen_plans'"
    ).fetchone():
        return
    rows = db.execute(
        """SELECT p.plan_json,p.plan_id,p.session_id,p.plan_sha256
        FROM mcp_frozen_plans p JOIN scientific_daemon_runs r USING(session_id,plan_id)
        WHERE (r.dispatched_at IS NOT NULL OR r.status IN ('running','completed'))
        AND EXISTS(SELECT 1 FROM json_each(p.plan_json,'$.session_roots') s
            WHERE s.value=?)
        """,
        (sha,),
    )
    for row in rows:
        plan = decode_receipt_json(row["plan_json"])
        verify_frozen_plan(plan, row["session_id"], row["plan_id"], row["plan_sha256"])
        if (
            plan.get("plan_kind") != "tier1_kernel"
            or plan.get("exploratory_code")
            or plan.get("graph_steps")
            or (plan.get("kernel") or {}).get("kernel_id")
            not in {"matrix_audit", "donor_forensics", "snrna_droplet_qc"}
            or plan.get("epistemic_purpose") in {"method_benchmark", "confirmatory"}
        ):
            raise ValueError(
                "Benchmark target already reached an outcome-bearing execution"
            )


def _native_target(flow, db, ref, unit_column, port, target_membership):
    import h5py
    from pydantic import TypeAdapter

    from devbench.core.hdf5_custody import validate_hdf5_tree
    from devbench.core.population_data import bound_query_file
    from devbench.engine.partition_authority import _identifiers
    from devbench.mcp.context import PUBLIC, check_embargo, guarded_digest

    port = TypeAdapter(_Name).validate_python(port)
    unit_column = TypeAdapter(_Name).validate_python(unit_column)
    sha = TypeAdapter(_SHA).validate_python(ref["sha256"])
    sid = flow.lineage_id
    check_embargo(db, [sha])
    _require_outcome_blind_target(db, sha)
    if guarded_digest(db, sid, [sha]):
        raise ValueError("Benchmark target is outside the current public investigation")
    row = db.execute(
        """SELECT * FROM mcp_artifacts WHERE session_id=? AND artifact_id=?
        AND sha256=? AND status='current' AND producer_step_id IS NULL""",
        (sid, ref["artifact_id"], sha),
    ).fetchone()
    if not row or row["classification"] not in PUBLIC:
        raise ValueError("Benchmark target requires a current, admitted input")
    artifact = decode_receipt_json(row["ref_json"])
    detail = decode_receipt_json(row["detail_json"])
    if (
        artifact.get("kind") != "expression_matrix"
        or artifact.get("format") != "h5ad"
        or detail.get("source_sha256") != sha
        or artifact["sha256"] != sha
        or artifact["artifact_id"] != ref["artifact_id"]
    ):
        raise ValueError("Benchmark target requires the exact admitted H5AD")
    retained = _event(
        db,
        sid,
        "mcp_input_admitted",
        {
            "artifact_id": artifact["artifact_id"],
            "sha256": sha,
            "declaration_sha256": digest(detail),
            "representation_class": artifact["representation_class"],
        },
    )
    with (
        bound_query_file(Path(row["path"]), sha, artifact["size_bytes"]) as stream,
        h5py.File(stream, "r") as h5,
    ):
        validate_hdf5_tree(h5)
        x = h5["X"]
        n = (x.shape if isinstance(x, h5py.Dataset) else x.attrs["shape"])[0]
        ids = _identifiers(h5["obs"], unit_column, n)
        if digest(sorted(set(ids))) != target_membership:
            raise ValueError(
                "Target H5AD biological units differ from the withheld partition"
            )
    return {
        "artifact_id": artifact["artifact_id"],
        "sha256": sha,
        "unit_column": unit_column,
        "port": port,
        "unit_membership_sha256": target_membership,
        "admission_sha256": retained["sha256"],
    }


def stage_benchmark_split(
    flow,
    db,
    *,
    source: Path,
    source_sha256: str,
    actor: str,
    target_input=None,
    target_unit_column="donor_id",
    target_port="expression",
):
    """Operator intake. Only the feature CSV may be registered as an arm input."""
    require_same_ledger_transaction(db, flow.ledger)
    raw = read_bounded_file(source, _LIMIT)
    if hashlib.sha256(raw).hexdigest() != source_sha256 or not actor.strip():
        raise ValueError("Benchmark staging requires exact source custody and actor")
    matrices, truth, part, units = _split_rows(raw, source.suffix.lower().lstrip("."))
    vault = _vault(flow, "features")
    feature_sha = vault.put(matrices["combined"])
    fit_sha = vault.put(matrices["fit"])
    evaluation_sha = vault.put(matrices["evaluation"])
    target_vault = _vault(flow, "target_features")
    target_sha = target_vault.put(matrices["target"])
    target_combined = target_vault.put(
        matrices["fit"] + matrices["target"].split(b"\n", 1)[1]
    )
    sealed = {
        "actor": actor,
        "source_sha256": source_sha256,
        "features_sha256": feature_sha,
        "fit_data_sha256": fit_sha,
        "evaluation_features_sha256": evaluation_sha,
        "target_features_sha256": target_sha,
        "target_input_sha256": target_combined,
        "truth_sha256": _vault(flow, "truth").put(canonical(truth)),
        "evaluation_partition": part,
        "donor_membership_sha256": {p: digest(sorted(u)) for p, u in units.items()},
    }
    if target_input is not None:
        sealed["target_h5ad"] = _native_target(
            flow,
            db,
            target_input,
            target_unit_column,
            target_port,
            sealed["donor_membership_sha256"]["target"],
        )
    custody = PartitionAuthority(flow.ledger, source_sha256)
    protected = (source_sha256, sealed["truth_sha256"])
    if custody._prior_exposure(db, protected):
        raise ValueError("Benchmark truth was already exposed")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='mcp_artifacts'").fetchone():
        if db.execute(
            """SELECT 1 FROM mcp_artifacts WHERE sha256 IN (?,?) OR
            json_extract(detail_json,'$.source_sha256') IN (?,?) LIMIT 1""",
            (*protected, *protected),
        ).fetchone():
            raise ValueError("Previously admitted benchmark truth cannot be resealed")
    custody._protect(db, protected)
    sha = digest(sealed)
    _record(flow, db, "benchmark_split_staged", "e4-split-" + sha, sealed)
    return {
        "split_sha256": sha,
        "features_sha256": feature_sha,
        "features_path": str(vault.root / feature_sha),
        "fit_path": str(vault.root / fit_sha),
        "evaluation_features_path": str(vault.root / evaluation_sha),
        "target_features_path": str(target_vault.root / target_sha),
        "target_input_path": str(target_vault.root / target_combined),
        "fit_data_sha256": fit_sha,
        "evaluation_features_sha256": evaluation_sha,
        "target_features_sha256": target_sha,
        "target_input_sha256": target_combined,
    }


def _split(flow, db, protocol):
    row = _lookup(db, flow.lineage_id, "e4-split-" + protocol["split_sha256"])
    if not row or row["record"]["event"] != "benchmark_split_staged":
        raise ValueError("An independently staged benchmark partition is required")
    split = row["record"]["state"]
    if (
        digest(split) != protocol["split_sha256"]
        or split["evaluation_partition"] != protocol["evaluation_partition"]
    ):
        raise ValueError("Benchmark partition differs from its staging receipt")
    return split


def _aim_target(db, sid, aim_id, version, sha):
    row = db.execute(
        "SELECT body FROM mcp_aims WHERE session_id=? AND aim_id=? AND version=?",
        (sid, aim_id, version),
    ).fetchone()
    body = decode_receipt_json(row[0]) if row else {}
    if sha not in body.get("input_sha256s", []) or sha not in body.get(
        "evaluation_sha256s", []
    ):
        raise ValueError(
            "Target H5AD must match the aim's preregistered evaluation input"
        )

    approval = _event(
        db,
        sid,
        "thesis_aims",
        {
            "action": "approve",
            "aim.definition.aim_id": aim_id,
            "aim.version": version,
        },
    )
    if approval["record"]["state"]["aim"]["definition"] != body:
        raise ValueError("Target binding differs from the retained approved aim")


def _current(flow, db, aim, version, branch, axis=None):
    require_same_ledger_transaction(db, flow.ledger)
    row = db.execute(
        """SELECT a.inference_class FROM aim_epistemic_state a JOIN branch_registry b
        USING(lineage_id,aim_id) WHERE a.lineage_id=? AND a.aim_id=? AND a.aim_version=?
        AND a.invalidated_by_basis IS NULL AND b.branch_id=? AND b.status='active'
        AND b.branch_kind IN ('method_benchmark','sensitivity')""",
        (flow.lineage_id, aim, version, branch),
    ).fetchone()
    if not row or (axis is not None and axis != row[0]):
        raise ValueError(
            "Benchmark requires a current aim version and comparison branch"
        )


def classical_baseline_catalog():
    """Repository-owned supervised numerical baselines with independent references."""
    sources = {
        "ridge": LINEAR_BASELINE_SOURCE,
        "nearest_neighbor": NEAREST_NEIGHBOR_BASELINE_SOURCE,
    }
    return {
        executable_digest(
            {
                "exploratory_code": {
                    "source_code": source,
                    "language": "python",
                    "base_image_id": EXPLORATORY_IMAGE_ID,
                }
            }
        ): family
        for family, source in sources.items()
    }


def register_classical_baseline(flow, db, *, kernel_plan, reference_family, actor):
    """Bind a repository-curated implementation to a checked numerical reference.

    A registered arm must reproduce that reference on every evaluation item.
    A method without a supported independent reference cannot earn baseline status.
    """
    from devbench.mcp.registry import catalog
    from devbench.mcp.schemas import StrictValidator

    require_same_ledger_transaction(db, flow.ledger)
    kernel = kernel_plan["kernel"]
    owner = catalog().get(kernel["kernel_id"])
    pin = kernel_plan["runtime_pin"]["steps"]["root"]
    if (
        not actor.strip()
        or not owner
        or kernel["kernel_id"]
        not in {
            "bulk_de",
            "bulk_continuous_contrast",
            "scrna_pseudobulk_dreamlet",
            "scrna_propeller",
            "scrna_tradeseq",
            "rna_pathway_camera",
            "phenotype_prediction",
            "perturbation_response",
        }
        or kernel_plan.get("exploratory_code")
        or not StrictValidator(owner.parameters).is_valid(kernel["parameters"])
        or kernel["version"] != "1"
        or pin.get("kernel_id") != kernel["kernel_id"]
        or pin.get("version") != kernel["version"]
        or pin.get("oci_image_digest") not in owner.images
        or reference_family not in classical_baseline_catalog().values()
    ):
        raise ValueError(
            "Registration requires a curated executable and independent reference"
        )
    sha = executable_digest(kernel_plan)
    state = {
        "executable_sha256": sha,
        "reference_family": reference_family,
        "axes": list(owner.axes),
        "parameters": kernel["parameters"],
        "actor": actor,
        "kernel_id": kernel["kernel_id"],
        "runtime_pin": pin,
    }
    row = _record(
        flow, db, "classical_baseline_registered", "e4-classical-" + sha, state
    )
    return {"executable_sha256": sha, "registration_sha256": row["sha256"]}


def _classical_family(flow, db, p, arm):
    if family := classical_baseline_catalog().get(arm.executable_sha256):
        binary = any(
            c.metric in {"accuracy", "null_fpr", "power", "empirical_fdp"}
            for c in p.criteria
        )
        if arm.parameters != ({"output_mode": "binary"} if binary else {}):
            raise ValueError(
                "Classical comparator requires fixed, independently fitted parameters"
            )
        return family, binary
    retained = _lookup(db, flow.lineage_id, "e4-classical-" + arm.executable_sha256)
    if retained and retained["record"]["event"] == "classical_baseline_registered":
        reg = retained["record"]["state"]
        if p.axis_b_class in reg["axes"] and digest(arm.parameters) == digest(
            reg["parameters"]
        ):
            return reg["reference_family"], any(
                c.metric in {"accuracy", "null_fpr", "power", "empirical_fdp"}
                for c in p.criteria
            )
    raise ValueError(
        "Unregistered classical baseline or missing independent numerical reference"
    )


def _validate_roster(flow, db, p):
    roster = {c.method_id: c for c in p.candidates}
    identities = {(c.executable_sha256, digest(c.parameters)) for c in p.candidates}
    if len(roster) != len(p.candidates) or len(identities) != len(p.candidates):
        raise ValueError("Duplicate method or executable/parameter combination")
    if len(set(p.mandatory_baselines)) != len(p.mandatory_baselines) or any(
        m not in roster or roster[m].method_class != "classical"
        for m in p.mandatory_baselines
    ):
        raise ValueError("Every mandatory baseline must be a named classical arm")
    for name in p.mandatory_baselines:
        _classical_family(flow, db, p, roster[name])
    known = classical_baseline_catalog()
    for arm in p.candidates:
        if (
            arm.executable_sha256 in known
            and arm.method_id not in p.mandatory_baselines
        ):
            raise ValueError(
                "A registered comparator cannot enter as its own challenger"
            )
        if set(arm.parameters) != set(arm.parameter_origins):
            raise ValueError("Every benchmark parameter requires attribution")
        for name, origin in arm.parameter_origins.items():
            if origin.origin == "user_prespecified":
                validate_attribution(
                    db,
                    flow.lineage_id,
                    name,
                    digest(arm.parameters[name]),
                    origin.fact_sha256,
                )
            elif origin.fact_sha256 is not None:
                raise ValueError("Only user requirements bind a requirement fact")


def _has_results(flow, db, aim, version):
    dispatched = db.execute(
        """SELECT 1 FROM scientific_records WHERE lineage_id=?
        AND kind='adaptive_event' AND json_extract(payload,'$.event')='dispatch'
        AND json_extract(payload,'$.state.envelope.step.aim_id')=?
        AND (json_extract(payload,'$.state.envelope.step.branch_kind')
             ='method_benchmark'
        OR json_extract(payload,'$.state.envelope.step.purpose')='qualified_inference')
        LIMIT 1""",
        (flow.lineage_id, aim),
    ).fetchone()
    if dispatched:
        return True
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='mcp_frozen_plans'"
    ).fetchone():
        return False
    return bool(
        db.execute(
            """SELECT 1 FROM scientific_daemon_runs r JOIN mcp_frozen_plans p
        USING(session_id,plan_id) WHERE p.session_id=?
        AND json_extract(p.plan_json,'$.aim_id')=?
        AND json_extract(p.plan_json,'$.aim_version')=? AND
        json_extract(p.plan_json,'$.epistemic_purpose')
        IN ('method_benchmark','confirmatory') LIMIT 1""",
            (flow.lineage_id, aim, version),
        ).fetchone()
    )


def freeze_protocol(flow, db, protocol: dict, *, aim_id, aim_version, branch_id):
    p = _Protocol.model_validate(protocol)
    _current(flow, db, aim_id, aim_version, branch_id, p.axis_b_class)
    _validate_roster(flow, db, p)
    if (
        p.evaluator_sha256 != EVALUATOR_SHA256
        or any(_DIRECTIONS.get(c.metric) != c.direction for c in p.criteria)
        or len({c.metric for c in p.criteria}) != len(p.criteria)
    ):
        raise ValueError("Unsupported evaluator, metric or direction")
    for criterion in p.criteria:
        if criterion.metric in {"mae", "rmse"}:
            valid = criterion.threshold >= 0
        else:
            minimum = -1 if criterion.metric == "spearman" else 0
            valid = minimum <= criterion.threshold <= 1
        if not valid:
            raise ValueError("Threshold outside the defined benchmark metric range")
    protocol = p.model_dump(mode="json")
    split = _split(flow, db, protocol)
    if native := split.get("target_h5ad"):
        _aim_target(db, flow.lineage_id, aim_id, aim_version, native["sha256"])
    basis_id = "basis:benchmark_protocol:" + p.protocol_id
    body = {
        "protocol": protocol,
        "aim_id": aim_id,
        "aim_version": aim_version,
        "branch_id": branch_id,
        "basis_id": basis_id,
    }
    prior = _lookup(db, flow.lineage_id, basis_id)
    if (
        not prior
        and db.execute(
            """SELECT 1 FROM scientific_records WHERE lineage_id=?
        AND json_extract(payload,'$.event')='benchmark_protocol_frozen'
        AND json_extract(payload,'$.state.aim_id')=?
        AND json_extract(payload,'$.state.aim_version')=?""",
            (flow.lineage_id, aim_id, aim_version),
        ).fetchone()
    ):
        raise ValueError(
            "A current aim version already owns a frozen benchmark protocol"
        )
    if not prior and _has_results(flow, db, aim_id, aim_version):
        raise ValueError(
            "Benchmark criteria must precede every comparison or target fit"
        )
    frozen = _record(flow, db, "benchmark_protocol_frozen", basis_id, body)
    if not prior:
        flow.record_basis(basis_id, "review_basis", frozen["sha256"], connection=db)
    _get_protocol(flow, db, basis_id)
    return {"basis_id": basis_id, "sha256": frozen["sha256"]}


def _get_protocol(flow, db, basis_id):
    row = _lookup(db, flow.lineage_id, basis_id)
    basis = flow._state(db).basis.get(basis_id, {})
    if (
        not row
        or row["record"]["event"] != "benchmark_protocol_frozen"
        or basis.get("kind") != "review_basis"
        or basis["sha256"] != row["sha256"]
    ):
        raise ValueError(
            "Benchmark comparison requires its current frozen protocol basis"
        )
    body = row["record"]["state"]
    _current(flow, db, body["aim_id"], body["aim_version"], body["branch_id"])
    _validate_roster(flow, db, _Protocol.model_validate(body["protocol"]))
    return row


def executable_digest(plan):
    """Identity of the executable independent of trial parameters and run IDs."""
    if code := plan.get("exploratory_code"):
        return digest(
            {
                "source_sha256": hashlib.sha256(
                    code["source_code"].encode()
                ).hexdigest(),
                "image": code["base_image_id"],
                "language": code["language"],
            }
        )
    return digest(
        {
            "kernel_id": plan["kernel"]["kernel_id"],
            "version": plan["kernel"]["version"],
            "runtime_pin": plan["runtime_pin"]["steps"]["root"],
        }
    )


def _bound_views(split, arm, bindings, target=False):
    layout = arm.get("input_views")
    if layout is None:
        if len(bindings) != 1:
            raise ValueError("The frozen benchmark requires one combined input")
        layout = {next(iter(bindings)): "combined"}
    available = {
        "combined": split["target_input_sha256" if target else "features_sha256"],
        "fit": split["fit_data_sha256"],
        "evaluation": split[
            "target_features_sha256" if target else "evaluation_features_sha256"
        ],
    }
    return {port: available[name] for port, name in layout.items()}


def _arm_for_plan(flow, db, row, plan):
    body = row["record"]["state"]
    p = body["protocol"]
    split = _split(flow, db, p)
    if (
        any(
            plan.get(k) for k in ("graph_steps", "sweep_spec", "depends_on", "held_out")
        )
        or plan.get("epistemic_purpose") != "method_benchmark"
        or not all(
            plan.get(k) == body[k] for k in ("aim_id", "aim_version", "branch_id")
        )
        or plan.get("session_id") != flow.lineage_id
    ):
        raise ValueError(
            "Benchmark plan scope or feature partition differs from protocol"
        )
    sha = executable_digest(plan)
    params = (plan.get("exploratory_code") or plan["kernel"]).get("parameters", {})
    for arm in p["candidates"]:
        if (
            arm["executable_sha256"] == sha
            and digest(arm["parameters"]) == digest(params)
            and plan.get("parameter_origins", {})
            == {k: v["origin"] for k, v in arm["parameter_origins"].items()}
        ):
            views = _bound_views(split, arm, plan["input_bindings"])
            if views != {
                port: r["sha256"] for port, r in plan["input_bindings"].items()
            } or set(plan.get("session_roots", ())) != set(views.values()):
                raise ValueError(
                    "Benchmark plan differs from the frozen partition views"
                )
            return arm
    raise ValueError(
        "Benchmark executable, parameters or attribution differ from protocol"
    )


def validate_benchmark_plan(flow, db, plan):
    matches = [
        p
        for p in plan.get("basis_uses", ())
        if p["basis_id"].startswith("basis:benchmark_protocol:")
    ]
    if len(matches) != 1 or matches[0]["use"] != "compute":
        raise ValueError(
            "Benchmark plan requires exactly one frozen protocol compute basis"
        )
    row = _get_protocol(flow, db, matches[0]["basis_id"])
    if matches[0]["sha256"] != row["sha256"]:
        raise ValueError("Benchmark plan binds a different protocol digest")
    return _arm_for_plan(flow, db, row, plan)


def _predictions(raw, fmt, item_column="item_id", value_column="prediction"):
    if fmt == "json":
        values = decode_receipt_json(raw)
        if isinstance(values, dict) and (item_column, value_column) == (
            "item_id",
            "prediction",
        ):
            if any(type(v) not in (float, int) for v in values.values()):
                raise ValueError("Predictions must map item IDs to finite numbers")
            return values
        if not isinstance(values, list) or not all(
            isinstance(row, dict) for row in values
        ):
            raise ValueError("Expected complete item-keyed benchmark records")
        rows = values
    else:
        columns, rows = _table(raw, fmt)
        if not {item_column, value_column} <= set(columns) or len(columns) != len(
            set(columns)
        ):
            raise ValueError("Declared benchmark columns are absent or ambiguous")
    result = {}
    for row in rows:
        item = row.get(item_column)
        value = row.get(value_column)
        if (
            type(item) is not str
            or not item
            or item in result
            or None in row
            or type(value) not in (str, int, float)
        ):
            raise ValueError("Invalid or duplicate benchmark prediction")
        result[item] = float(value)
    return result


def _verify_run(flow, db, frozen, run_id, output_port, method):
    from devbench.mcp.approval import _current_basis

    sid = flow.lineage_id
    row = db.execute(
        """SELECT r.*,p.plan_json,p.plan_sha256 AS frozen_sha
        FROM scientific_daemon_runs r JOIN mcp_frozen_plans p USING(session_id,plan_id)
        WHERE r.session_id=? AND r.run_id=? AND r.status='completed'
        AND r.cleanup_state='confirmed'""",
        (sid, run_id),
    ).fetchone()
    if not row:
        raise ValueError("A completed sealed benchmark run is required")
    plan = decode_receipt_json(row["plan_json"])
    verify_frozen_plan(plan, sid, row["plan_id"], row["frozen_sha"])
    _current_basis(db, plan)
    arm = validate_benchmark_plan(flow, db, plan)
    if (
        arm != method
        or arm["output_port"] != output_port
        or row["frozen_sha"] != row["plan_sha256"]
        or not any(p["sha256"] == frozen["sha256"] for p in plan["basis_uses"])
    ):
        raise ValueError("Candidate output differs from its exact frozen plan")
    freeze = _event(
        db,
        sid,
        "mcp_plan_frozen",
        {
            "plan_id": row["plan_id"],
            "plan_sha256": row["frozen_sha"],
            "branch_id": plan["branch_id"],
        },
    )
    if freeze["revision"] <= frozen["revision"]:
        raise ValueError("The benchmark protocol must precede candidate planning")
    receipt_sha, _, receipt = _seal(db, sid, row, plan, freeze["revision"])
    ref = receipt["outputs"].get(output_port)
    if not ref or not _archive(db, sid, plan, receipt, ref["sha256"]):
        raise ValueError("A verified archived candidate output is required")
    artifact = db.execute(
        """SELECT path FROM mcp_artifacts WHERE session_id=? AND artifact_id=?
        AND sha256=? AND producer_step_id=? AND status='current'""",
        (sid, ref["artifact_id"], ref["sha256"], run_id),
    ).fetchone()
    raw = read_bounded_file(Path(artifact[0]), _LIMIT) if artifact else b""
    if hashlib.sha256(raw).hexdigest() != ref["sha256"]:
        raise ValueError("Candidate output changed during verification")
    return _predictions(
        raw, ref["format"], method["item_column"], method["value_column"]
    ), {
        "run_id": run_id,
        "output_port": output_port,
        "receipt_sha256": receipt_sha,
        "plan_sha256": row["frozen_sha"],
        "output_sha256": ref["sha256"],
        "input_bindings": {k: v["sha256"] for k, v in plan["input_bindings"].items()},
        "tier1_kernel": bool(plan.get("kernel") and not plan.get("exploratory_code")),
    }


def _metric(metric, y, pred):
    import numpy as np
    from scipy.stats import spearmanr

    if metric == "mae":
        return np.mean(np.abs(y - pred))
    if metric == "rmse":
        return np.sqrt(np.mean((y - pred) ** 2))
    if metric == "spearman":
        if len(set(y)) < 2 or len(set(pred)) < 2:
            raise ValueError("Spearman correlation requires two varying measurements")
        return spearmanr(y, pred).statistic
    if not set(y) <= {0, 1} or not set(pred) <= {0, 1}:
        raise ValueError(
            "Call-based metrics require binary truth and prespecified calls"
        )
    if metric == "accuracy":
        return np.mean(y == pred)
    if metric == "empirical_fdp":
        return np.sum((y == 0) & (pred == 1)) / max(1, np.sum(pred))
    selected = y == int(metric == "power")
    if not np.any(selected):
        raise ValueError("Benchmark truth lacks the required control group")
    return np.mean(pred[selected])


def _family_calls(truth, values, alpha):
    """Apply BH across each complete pre-labelled independent calibration family."""
    from scipy.stats import false_discovery_control

    if truth.keys() != values.keys() or any(not 0 <= v <= 1 for v in values.values()):
        raise ValueError("BH calls require a finite p-value for every frozen item")
    families: dict[str, list[str]] = defaultdict(list)
    for item, (unit, _) in truth.items():
        families[unit].append(item)
    calls = {}
    for members in families.values():
        q = false_discovery_control([values[item] for item in members], method="bh")
        calls.update(
            (item, int(v <= alpha)) for item, v in zip(members, q, strict=True)
        )
    return calls


def _score(truth, predictions, criteria):
    import numpy as np

    if set(predictions) != set(truth):
        raise ValueError("Predictions must cover the complete verified item universe")
    by_donor: dict[str, list] = defaultdict(list)
    for item, (donor, value) in truth.items():
        by_donor[donor].append((value, predictions[item]))
    scores = {}
    for criterion in criteria:
        metric = criterion["metric"]
        estimates = []
        for pairs in by_donor.values():
            y, pred = np.array(pairs, dtype=float).T
            if not np.all(np.isfinite(pred)):
                raise ValueError("Benchmark predictions must be finite")
            estimates.append(_metric(metric, y, pred))
        score = float(np.mean(estimates))
        if not math.isfinite(score):
            raise ValueError("Undefined benchmark estimate")
        scores[metric] = score
    return scores


def _choose(protocol, scores):
    criteria = protocol["criteria"]

    def oriented(metrics):
        return tuple(
            metrics[c["metric"]] * (1 if c["direction"] == "maximize" else -1)
            for c in criteria
        )

    threshold = oriented({c["metric"]: c["threshold"] for c in criteria})
    ranks = {name: oriented(values) for name, values in scores.items()}
    baselines = protocol["mandatory_baselines"]
    eligible = [
        name
        for name, rank in ranks.items()
        if all(value >= minimum for value, minimum in zip(rank, threshold, strict=True))
    ]

    def superior(left, right):
        for a, b in zip(left, right, strict=True):
            if not math.isclose(a, b, rel_tol=1e-8, abs_tol=1e-10):
                return a > b
        return False

    # Thresholds gate eligibility. The frozen metric order then breaks ties,
    # including increased power at the same empirical null error.
    eligible = [
        name
        for name in eligible
        if name in baselines or all(superior(ranks[name], ranks[b]) for b in baselines)
    ]
    if not eligible:
        return None, False
    for index in range(len(criteria)):
        best = max(ranks[n][index] for n in eligible)
        eligible = [
            n
            for n in eligible
            if math.isclose(ranks[n][index], best, rel_tol=1e-8, abs_tol=1e-10)
        ]
    order = [m["method_id"] for m in protocol["candidates"]]
    winner = next(n for n in [*baselines, *order] if n in eligible)
    return winner, True


def classical_predictions(raw: bytes, *, family="ridge", output_mode="continuous"):
    if family not in {"ridge", "nearest_neighbor"} or output_mode not in {
        "binary",
        "continuous",
    }:
        raise ValueError("Unsupported classical reference or output mode")
    return _reference_predictions(raw, family, output_mode == "binary")


def _reference_predictions(raw, family, binary):
    """Verify the published fitted arm against a separate NumPy implementation."""
    import numpy as np

    columns, records = _table(raw, "csv")
    rows = list(records)
    fields = [
        c for c in columns if c not in {"item_id", "unit_id", "partition", "truth"}
    ]
    fit = [r for r in rows if r["partition"] == "fit"]
    test = [r for r in rows if r["partition"] != "fit"]
    counts = Counter(r["unit_id"] for r in fit)
    weights = np.array([1.0 / (len(counts) * counts[r["unit_id"]]) for r in fit])
    targets = np.array([float(r["truth"]) for r in fit])
    if binary and (
        set(targets) != {0, 1}
        or any(
            len({r["unit_id"] for r in fit if float(r["truth"]) == label}) < 2
            for label in (0, 1)
        )
    ):
        raise ValueError(
            "Binary calibration requires replicated fit donors for both labels"
        )
    x = np.array([[float(r[c]) for c in fields] for r in fit])
    t = np.array([[float(r[c]) for c in fields] for r in test])
    center = weights @ x
    scale = np.sqrt(weights @ ((x - center) ** 2))
    scale[scale == 0] = 1.0
    x, t = (x - center) / scale, (t - center) / scale
    mean = float(weights @ targets)
    if family == "ridge":
        beta = np.linalg.solve(
            x.T @ (weights[:, None] * x) + 0.001 * np.eye(len(fields)),
            x.T @ (weights * (targets - mean)),
        )
        out = mean + t @ beta
    else:
        if len(x) * len(t) * len(fields) > 20_000_000:
            raise ValueError(
                "Nearest-neighbor evaluation exceeds bounded numerical work"
            )
        out = []
        for point in t:
            distances = ((x - point) ** 2).sum(axis=1)
            nearest = distances == distances.min()
            out.append(np.average(targets[nearest], weights=weights[nearest]))
    return {
        r["item_id"]: int(v >= 0.5) if binary else float(v)
        for r, v in zip(test, out, strict=True)
    }


def _verify_classical_fit(flow, db, p, method, split, predictions):
    family, binary = _classical_family(flow, db, p, method)
    with _vault(flow, "features").open(split["features_sha256"]) as handle:
        expected = _reference_predictions(handle.read(_LIMIT + 1), family, binary)
    if predictions.keys() != expected.keys() or any(
        not math.isclose(v, predictions[k], rel_tol=1e-8, abs_tol=1e-10)
        for k, v in expected.items()
    ):
        raise ValueError(
            "Classical output differs from its independently fitted reference"
        )
    return expected, {
        "reference_family": family,
        "fit_data_sha256": split["fit_data_sha256"],
        "fit_units_sha256": split["donor_membership_sha256"]["fit"],
        "evaluation_units_sha256": split["donor_membership_sha256"][
            p.evaluation_partition
        ],
        "reference_predictions_sha256": digest(expected),
    }


# The evaluator identity covers parsing, donor weighting, metric semantics and
# the deterministic selection rule. An implementation change requires a new freeze.
EVALUATOR_SHA256 = digest(
    {
        "code": [
            inspect.getsource(f)
            for f in (
                _table,
                _predictions,
                _metric,
                _score,
                _family_calls,
                _choose,
                _reference_predictions,
            )
        ],
        "runtime": {
            package: version(package) for package in ("numpy", "scipy", "pyarrow")
        },
    }
)


def _check_attempts(flow, db, frozen, evidence):
    # Reject cherry-picking among repeated executions or plans of the same arm.
    rows = db.execute(
        """SELECT r.run_id FROM scientific_daemon_runs r JOIN mcp_frozen_plans p
        USING(session_id,plan_id) WHERE p.session_id=? AND EXISTS (
        SELECT 1 FROM json_each(p.plan_json,'$.basis_uses') pin
        WHERE json_extract(pin.value,'$.basis_id')=?)""",
        (flow.lineage_id, frozen["record"]["state"]["basis_id"]),
    )
    if {r[0] for r in rows} != {
        out.run_id for out in evidence.candidate_outputs.values()
    }:
        raise ValueError(
            "Selection must account for every prospective benchmark attempt"
        )


def select_benchmark(flow, db, *, basis_id, evidence, branch_id):
    frozen = _get_protocol(flow, db, basis_id)
    body = frozen["record"]["state"]
    p = body["protocol"]
    envelope = _Evidence.model_validate(evidence)
    methods = {m["method_id"]: m for m in p["candidates"]}
    if (
        set(envelope.candidate_outputs) != set(methods)
        or body["branch_id"] != branch_id
        or p["evaluator_sha256"] != EVALUATOR_SHA256
    ):
        raise ValueError(
            "Selection requires the frozen branch, evaluator and complete roster"
        )
    split = _split(flow, db, p)
    _check_attempts(flow, db, frozen, envelope)
    with _vault(flow, "truth").open(split["truth_sha256"]) as handle:
        truth = decode_receipt_json(handle.read(_LIMIT + 1))
    scores, inputs, fits = {}, {}, {}
    parsed = _Protocol.model_validate(p)
    for name, output in envelope.candidate_outputs.items():
        predictions, artifact = _verify_run(
            flow, db, frozen, output.run_id, output.output_port, methods[name]
        )
        if name in p["mandatory_baselines"]:
            predictions, fits[name] = _verify_classical_fit(
                flow,
                db,
                parsed,
                _Method.model_validate(methods[name]),
                split,
                predictions,
            )
        if (alpha := methods[name]["adjust_p_values_at"]) is not None:
            predictions = _family_calls(truth, predictions, alpha)
        inputs[name] = artifact
        scores[name] = _score(truth, predictions, p["criteria"])
    selected, passed = _choose(p, scores)
    evaluator = _record(
        flow,
        db,
        "benchmark_evaluator_result",
        "e4-result-" + frozen["sha256"],
        {
            "evaluator_sha256": EVALUATOR_SHA256,
            "protocol_sha256": frozen["sha256"],
            "split_sha256": p["split_sha256"],
            "inputs": inputs,
            "classical_fit_evidence": fits,
            "scores": scores,
        },
    )
    method = methods.get(selected, {})
    decision = {
        "aim_id": body["aim_id"],
        "aim_version": body["aim_version"],
        "selected_branch": branch_id,
        "selected_method": selected,
        "baseline_comparison_passed": passed,
        "selection_conditional": True,
        "criteria_frozen_before_fit": True,
        "evaluation_partition": p["evaluation_partition"],
        "split_sha256": p["split_sha256"],
        "protocol_sha256": frozen["sha256"],
        "evaluator_sha256": EVALUATOR_SHA256,
        "evaluator_result_sha256": evaluator["sha256"],
        "criteria": p["criteria"],
        "scores": scores,
        "classical_fit_evidence": fits,
        "fit_data_sha256": split["fit_data_sha256"],
        "fit_units_sha256": split["donor_membership_sha256"]["fit"],
        "target_features_sha256": split["target_features_sha256"],
        "target_input_sha256": split["target_input_sha256"],
        "selected_output_sha256": inputs[selected]["output_sha256"]
        if selected
        else None,
        "target_units_sha256": split["donor_membership_sha256"]["target"],
        "axis_b_class": p["axis_b_class"],
        "selected_executable_sha256": method.get("executable_sha256"),
        "selected_parameters": method.get("parameters"),
        "selected_method_class": method.get("method_class"),
        "selected_target_inputs": _bound_views(
            split, method, inputs[selected]["input_bindings"], target=True
        )
        if selected
        else {},
        "clinical_release_allowed": False,
    }
    if native := split.get("target_h5ad"):
        _aim_target(
            db, flow.lineage_id, body["aim_id"], body["aim_version"], native["sha256"]
        )
        verified = _native_target(
            flow,
            db,
            native,
            native["unit_column"],
            native["port"],
            split["donor_membership_sha256"]["target"],
        )
        if verified != native:
            raise ValueError("Target H5AD custody changed after the prospective freeze")
        decision["target_h5ad"] = verified
        if selected and inputs[selected]["tier1_kernel"]:
            decision["selected_target_inputs"] = {native["port"]: native["sha256"]}
    receipt = _record(
        flow,
        db,
        "benchmark_protocol_receipt",
        "e4-decision-" + frozen["sha256"],
        decision,
    )
    return {
        "selection_conditional": True,
        "selection_receipt_sha256": receipt["sha256"],
        "selected_method": selected,
        "baseline_comparison_passed": passed,
    }
