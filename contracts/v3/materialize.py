"""Build the self-contained Draft 2020-12 wire schema from reviewed T00 sources."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

type Object = dict[str, Any]

HERE = Path(__file__).resolve().parent
CATALOG: Object = json.loads((HERE / "catalog.json").read_text(encoding="utf-8"))
TRANSITIONS: Object = json.loads((HERE / "transitions.json").read_text(encoding="utf-8"))
MAX_SAFE = 2**53 - 1


def urn(name: str) -> str:
    return str(CATALOG["domain"]).format(name=name)


def ref(name: str) -> Object:
    return {"$ref": f"#/$defs/{name}"}


def pattern(body: str) -> Object:
    # An absolute end, even on engines where $ alone permits a final newline.
    return {"type": "string", "pattern": "^" + body + r"(?![\s\S])"}


def primitives() -> Object:
    uuid = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
    stamp = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z"
    return {
        "S": {"type": "string", "minLength": 1},
        "I": pattern(uuid),
        "D": pattern("[0-9a-f]{64}"),
        "Hex32": pattern("[0-9a-f]{64}"),
        "Signature": pattern("[0-9a-f]{128}"),
        "Currency": pattern("[A-Z]{3}"),
        "U": {"type": "integer", "minimum": 0, "maximum": MAX_SAFE},
        "Positive": {"type": "integer", "minimum": 1, "maximum": MAX_SAFE},
        "PageSize": {"type": "integer", "minimum": 1, "maximum": 100},
        "Ppb": {"type": "integer", "minimum": 1, "maximum": 10**9},
        "F": {"type": "number", "minimum": -MAX_SAFE, "maximum": MAX_SAFE},
        "Nonnegative": ref("F") | {"minimum": 0},
        "PositiveReal": ref("F") | {"exclusiveMinimum": 0},
        "Probability": ref("F") | {"minimum": 0, "maximum": 1},
        "T": pattern(stamp) | {"format": "date-time"},
        "B": {"type": "boolean"},
        "false": {"const": False},
        "True": {"const": True},
    }


def field(code: str) -> Object:
    if code.endswith("?"):
        return {"anyOf": [field(code[:-1]), {"type": "null"}]}
    token = code.removeprefix("+")
    if token[0] in "[{":
        return {
            "type": "array",
            "items": field(token[1:-1]),
            "minItems": int(code.startswith("+")),
            "uniqueItems": token.startswith("{"),
            "x-order": "canonical-set" if token.startswith("{") else "sequence",
        }
    if token.startswith("@"):
        return ref("D") | {"x-targets": token[1:].split("|")}
    if token.startswith("!"):
        return ref("D") | {"x-raw": token[1:]}
    return ref(token)


def properties(**fields: Any) -> Object:
    return {"properties": fields}


def when(key: str, value: Any, **then: Any) -> Object:
    return {"if": properties(**{key: {"const": value}}), "then": properties(**then)}


NULL = {"type": "null"}
SET = {"not": NULL}
NONEMPTY = {"minItems": 1}
EMPTY = {"maxItems": 0}
PAIR = {"minItems": 2, "maxItems": 2}
NO = {"const": False}
YES = {"const": True}


def together(*names: str) -> Object:
    return {"oneOf": [properties(**dict.fromkeys(names, choice)) for choice in (NULL, SET)]}


def feature_rules() -> list[Object]:
    blank = dict.fromkeys(
        "effect standard_error lower_bound upper_bound p_value q_bh adjusted_p_holm".split(), NULL
    )
    return [
        when(
            "status",
            "estimated",
            reason_code=NULL,
            effect=SET,
            p_value=SET,
            q_bh=SET,
            convergence_status={"enum": ["converged", "exact"]},
        ),
        together("lower_bound", "upper_bound"),
        when(
            "status",
            "failed",
            reason_code={"enum": ["BUDGET_EXHAUSTED", "NONCONVERGENCE", "SINGULAR", "UNSUPPORTED"]},
            convergence_status={"enum": ["failed", "singular", "exhausted"]},
            **blank,
        ),
        when(
            "status",
            "filtered",
            reason_code={"const": "FILTERED"},
            convergence_status={"const": "not_run"},
            **blank,
        ),
        when(
            "status",
            "unavailable",
            reason_code={
                "enum": ["UNAVAILABLE", "MISSING_POPULATION", "MISSING_MEASUREMENT", "UNSUPPORTED"]
            },
            convergence_status={"const": "not_run"},
            **blank,
        ),
    ]


def conditions() -> dict[str, list[Object]]:
    dual = {"minItems": 2}
    ended = {"type": "string"}
    return {
        "LegacyIdentifier": [
            {
                "if": properties(kind={"const": "aim"}),
                "then": properties(session_id=SET),
                "else": properties(session_id=NULL),
            }
        ],
        "SourceRecord": [when("source", v, actor_id=SET) for v in ("user", "agent", "operator")],
        "TaskResult": [
            {
                "oneOf": [
                    properties(publication=SET, failure=NULL),
                    properties(publication=NULL, failure=SET),
                ]
            }
        ],
        "Usage": [
            {
                "if": properties(remote_cost_microunits={"type": "integer", "minimum": 1}),
                "then": properties(currency=SET),
            },
            when("remote_cost_microunits", 0, currency=NULL),
        ],
        "AgentSummary": [
            {
                "if": properties(event={"const": "proposal"}),
                "then": properties(proposal=SET),
                "else": properties(proposal=NULL),
            }
        ],
        "ProviderResponse": [
            when("status", "succeeded", outputs=SET, usage=SET, environment=SET),
            *[
                when("status", v, provider_task_id=SET)
                for v in ("accepted", "running", "cancelled", "failed", "succeeded")
            ],
            when("billing", "confirmed", usage=SET),
        ],
        "InputBinding": [
            when(
                "source",
                "root_artifact",
                artifact_digest=SET,
                predecessor_step=NULL,
                predecessor_port=NULL,
            ),
            when(
                "source",
                "predecessor_output",
                artifact_digest=NULL,
                predecessor_step=SET,
                predecessor_port=SET,
            ),
        ],
        "FrozenPlan": [
            when(
                "mode",
                "confirmatory",
                testing_family=SET,
                qualification_scope=SET,
                authorization_intent_id=SET,
                selection_protocol=SET,
            ),
            when("mode", "benchmark", selection_protocol=SET, testing_family=NULL),
            when("mode", "exploratory", testing_family=NULL),
        ],
        "ParameterManifest": [properties(parameters={"uniqueItems": True})],
        "DesignTemplate": [together("assignment_law", "assignment_commitment")],
        "Measurement": [
            when("kind", "continuous_normalized", declared_scale=SET),
            when("evidence", "SOURCE_ATTESTED", source_attestation=SET),
            when(
                "evidence", "VERIFIED_DERIVATION", transformation=SET, parent_measurements=NONEMPTY
            ),
            when(
                "kind",
                "count_preserving_aggregate",
                membership_proof=SET,
                parent_measurements=NONEMPTY,
                transformation=SET,
            ),
        ],
        "Requirement": [together("parameter", "normalized_value")],
        "PopulationSelector": [
            when("mode", "selected", annotation=SET, population=SET),
            when("mode", "all_cells", annotation=NULL, population=NULL),
        ],
        "QualificationManifest": [properties(assessor_signatures=dual)],
        "SpendIntent": [properties(approvals=PAIR)],
        "SealAuthorization": [properties(signatures=dual)],
        "FeatureResult": feature_rules(),
        "FisherOptions": [
            when("sampling", "exact", draws={"const": 0}),
            when("sampling", "uniform_plus_one", draws={"minimum": 1}),
        ],
        "SupportedStatement": [
            when("sharp_null_rejected", True, claim_type={"const": "fisher_sharp_null"})
        ],
        "AssignmentLaw": [
            {
                "if": properties(kind={"const": "paired_flip"}),
                "then": properties(arms={"const": ["control", "active"]}, pairing_map=SET),
                "else": properties(
                    arms={"minItems": 2, "maxItems": 256, "uniqueItems": True}, pairing_map=NULL
                ),
            }
        ],
        "BoundSpec": [
            {
                "if": properties(metric={"const": "slot"}),
                "then": properties(slot_id=SET),
                "else": properties(slot_id=NULL),
            },
            {
                "if": properties(metric={"enum": ["power", "coverage"]}),
                "then": properties(alternative=SET, side={"const": "lower"}),
                "else": properties(side={"const": "upper"}),
            },
        ],
        "SimulationProtocol": [properties(bound_specs={"uniqueItems": True})],
        "Review": [
            *[
                when("maximum_tier", t, diagnostic_results=NONEMPTY, qualification_proof=SET)
                for t in ("L2", "L3")
            ],
            when("maximum_tier", "L3", replication_evidence=dual),
            when(
                "verdict",
                "pass",
                independent_assessments=NONEMPTY,
                maximum_tier={"enum": ["L1", "L2", "L3"]},
            ),
            *[
                when("verdict", v, maximum_tier={"const": "none"}, reasons=NONEMPTY)
                for v in ("veto", "abstain")
            ],
        ],
        "ProbeResult": [
            when("status", "PASS", evidence=NONEMPTY, reason=NULL),
            when("status", "NOT_APPLICABLE", reason=SET),
        ],
        "GateEvidence": [
            when("status", "PASS", evidence=NONEMPTY),
            when("status", "NOT_APPLICABLE", justification=SET),
        ],
        "Bound": [
            {
                "if": properties(metric={"const": "slot"}),
                "then": properties(slot_id=SET),
                "else": properties(slot_id=NULL),
            }
        ],
        "ReleaseReport": [properties(gates={"minItems": 9, "maxItems": 9, "uniqueItems": True})],
        "ResourceBudget": [
            {
                "if": properties(max_remote_cost_microunits={"const": 0}),
                "then": properties(currency=NULL),
                "else": properties(currency=SET),
            }
        ],
        "RestoreTarget": [
            when("kind", "INPUT_ROOT", checkpoint=NULL),
            when("kind", "CHECKPOINT", checkpoint=SET),
        ],
        "BranchManage": [
            when("operation", "restore", target=SET, comparison=NULL),
            when("operation", "fork", target=SET, comparison=NULL),
            when("operation", "compare", comparison=SET, target=NULL),
            when("operation", "retire", target=NULL, comparison=NULL),
        ],
        "CheckpointPolicy": [
            when("mode", "chunk", chunk_size=SET, order=SET),
            when("mode", "step", chunk_size=NULL, order=NULL),
        ],
        "Attempt": [
            when("outcome", None, ended_at=NULL, resource_usage=NULL, failure_record=NULL),
            when("outcome", "succeeded", ended_at=ended, resource_usage=SET, failure_record=NULL),
            *[
                when("outcome", v, ended_at=ended, failure_record=SET)
                for v in ("failed", "interrupted", "abstained", "cancelled", "superseded")
            ],
            *[when("backend", v, provider_task_id=NULL) for v in ("local", "oci")],
        ],
        "WitnessResult": [
            {
                "if": properties(status={"const": "confirmed"}),
                "then": properties(receipt=SET),
                "else": properties(receipt=NULL),
            }
        ],
        "EligibilityDecision": [
            when(
                "eligible", False, reasons=NONEMPTY, applicable_evidence_ceiling={"const": "none"}
            ),
            when("eligible", True, reasons=EMPTY),
        ],
        "SubmissionResponse": [
            when("accepted", True, task_id=SET, receipt_digest=SET, next_cursor=SET),
            when(
                "accepted",
                False,
                task_id=NULL,
                receipt_digest=NULL,
                next_cursor=NULL,
                status={"const": "BLOCKED"},
                diagnostic_codes=NONEMPTY,
            ),
            {
                "if": properties(
                    status={"enum": ["SUCCEEDED", "FAILED", "ABSTAINED", "CANCELLED", "SUPERSEDED"]}
                ),
                "then": properties(terminal=YES, retryable=NO),
                "else": properties(terminal=NO),
            },
        ],
        "Exposure": [
            {
                "if": properties(disclosure_kind={"const": "public_reference"}),
                "then": properties(
                    partition_ids=EMPTY,
                    decision_program_id=NULL,
                    spend_intent_id=NULL,
                    originating_plan=NULL,
                    disclosed_payload=SET,
                ),
                "else": properties(partition_ids=NONEMPTY),
            },
            *[when("status", status, disclosed_payload=SET) for status in ("partial", "completed")],
            {
                "if": properties(spend_intent_id=SET),
                "then": properties(originating_plan=SET, decision_program_id=SET),
            },
        ],
        "PageContent": [properties(rows={"maxItems": 100})],
        "CatalogPage": [properties(methods={"maxItems": 100})],
        "StudyProjection": [properties(changes={"maxItems": 100})],
        "HumanDecision": [
            when("status", "approved", approvals=PAIR),
            when("status", "pending", approvals=EMPTY),
        ],
        "Attestation": [
            when("purpose", p, subject={"x-targets": [name]})
            for p, name in zip(
                CATALOG["enums"]["SignatureUse"],
                (
                    "SourceAttestation",
                    "IndependentAssessment",
                    "SealRequest",
                    "CursorBody",
                    "DisclosureGrant",
                    "TransferGrant",
                    "MigrationReceipt",
                ),
                strict=True,
            )
        ],
    }


def transition_rules(machine: str) -> list[Object]:
    return [
        when(
            "action",
            edge["action"],
            before={"enum": edge["from"]},
            after={"const": edge["to"]},
            evidence={
                "prefixItems": [properties(guard={"const": g}) for g in edge["require"]],
                "minItems": len(edge["require"]),
                "maxItems": len(edge["require"]),
            },
        )
        for edge in TRANSITIONS["machines"][machine]["edges"]
    ]


def materialize() -> Object:
    records = CATALOG["records"]
    names = sorted(records.keys() - {"Envelope"})
    definitions = primitives()
    for name, choices in CATALOG["enums"].items():
        definitions[name] = {"enum": choices, "x-identity": urn(name)}
    definitions["SchemaIdentity"] = {"enum": [urn(n) for n in names]}
    definitions["TypedPayload"] = {"type": "object", "anyOf": [ref(n) for n in names]}
    rules = conditions()
    for name, record in records.items():
        props = {k: field(v) for k, v in record["fields"].items()}
        schema: Object = {
            "type": "object",
            "properties": props,
            "additionalProperties": False,
            "required": list(props),
            "x-owner": record["owner"],
            "x-invariants": record["invariants"],
            "x-identity": urn(name),
        }
        if name == "Envelope":
            # The version selects exactly one payload. No trial decoding or open union.
            props["payload"] = {"type": "object"}
            schema["allOf"] = [when("schema_version", urn(n), payload=ref(n)) for n in names]
        elif name.endswith("Transition") and name != "Transition":
            schema["allOf"] = transition_rules(name.removesuffix("Transition"))
        elif rules.get(name):
            schema["allOf"] = rules[name]
        definitions[name] = schema
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": urn("Catalog"),
        "$defs": definitions,
        **ref("Envelope"),
    }


if __name__ == "__main__":
    print(json.dumps(materialize(), indent=2, ensure_ascii=False))
