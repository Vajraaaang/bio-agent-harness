"""Offline structural oracle. Digest resolution and safety require separate semantic checks."""

from __future__ import annotations

from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

import jsonschema  # type: ignore[import-untyped]
from contracts.v3.materialize import CATALOG as CATALOG
from contracts.v3.materialize import TRANSITIONS, materialize

from .codec import canonical

type Record = dict[str, Any]
ROOT = Path(__file__).resolve().parents[3]
SCHEMA = materialize()
FORMATS = jsonschema.FormatChecker()


def timestamp(value: Any) -> bool:
    if isinstance(value, str):
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
    return True


FORMATS.checks("date-time", raises=ValueError)(timestamp)
BASE = jsonschema.Draft202012Validator(SCHEMA, format_checker=FORMATS)
HEX = "a" * 64
ID = "00000000-0000-4000-8000-000000000001"
STAMP = "2030-01-01T00:00:00.000000Z"


@cache
def validator(name: str) -> Any:
    return BASE.evolve(schema=SCHEMA["$defs"][name])


def validate(name: str, payload: Record) -> None:
    size = len(canonical(payload))
    if name == "InvestigationHandoff" and size > 32768:
        raise ValueError("handoff size")
    error = next(validator(name).iter_errors(payload), None)
    if error is not None:
        raise ValueError(f"{name} {error.json_path}: {error.message}")
    check_order(name, payload)


def check_order(name: str, payload: Record) -> None:
    for key, code in CATALOG["records"][name]["fields"].items():
        if payload[key] is None:
            continue
        kind = code.strip("+[]{}?")
        if kind in CATALOG["records"]:
            rows = payload[key] if code[0] in "+[{" else [payload[key]]
            for row in rows:
                check_order(kind, row)
        if code.lstrip("+").startswith("{") and payload[key] != sorted(payload[key], key=canonical):
            raise ValueError(f"unsorted {name}.{key}")


def validate_envelope(wire: Record) -> None:
    validate("Envelope", wire)
    validate(wire["schema_version"].split(":")[-2], wire["payload"])


def sample(code: str) -> Any:
    if code.endswith("?"):
        return None
    if code[0] == "+":
        return [sample(code[2:-1])]
    if code[0] in "{[":
        return []
    if code[0] in "@!":
        return HEX
    if code in CATALOG["enums"]:
        return CATALOG["enums"][code][0]
    if code in CATALOG["records"]:
        return example(code)
    return {
        "Signature": "a" * 128,
        "T": STAMP,
        "S": "x",
        "I": ID,
        "B": True,
        "false": False,
        "True": True,
        "SchemaIdentity": "urn:devharness:v3:Genesis:1",
        "Hex32": HEX,
    }.get(code, 1)


def example(name: str) -> Record:
    """A fresh structural specimen. Placeholder references confer no authority."""
    row = {k: sample(t) for k, t in CATALOG["records"][name]["fields"].items()}
    pair = [HEX, "b" * 64]
    overrides: Record = {
        "SourceRecord": {"source": "fixture"},
        "AssignmentLaw": {"arms": ["control", "active"], "pairing_map": HEX},
        "BoundSpec": {"slot_id": ID},
        "Exposure": {"partition_ids": [ID]},
        "ReleaseReport": {"gates": [f"{n:064x}" for n in range(9)]},
        "TaskResult": {"publication": HEX},
        "AgentSummary": {"event": "wait"},
        "InputBinding": {"artifact_digest": HEX},
        "Review": {"maximum_tier": "L1", "independent_assessments": [HEX]},
        "FeatureResult": {
            "status": "failed",
            "reason_code": "SINGULAR",
            "convergence_status": "singular",
        },
        "QualificationManifest": {"assessor_signatures": pair},
        "SealAuthorization": {"signatures": pair},
        "SpendIntent": {"approvals": pair},
        "EligibilityDecision": {"eligible": True},
        "ResourceBudget": {"max_remote_cost_microunits": 0},
        "SubmissionResponse": {
            "task_id": ID,
            "terminal": False,
            "retryable": False,
            "receipt_digest": HEX,
            "next_cursor": HEX,
        },
        "SupportedStatement": {"sharp_null_rejected": False},
        "FisherOptions": {"draws": 0},
        "ProbeResult": {"evidence": [HEX]},
        "GateEvidence": {"evidence": [HEX]},
        "Bound": {"slot_id": ID},
        "WitnessResult": {"receipt": HEX},
        "BranchManage": {"target": HEX},
    }
    if name.endswith("Transition") and name != "Transition":
        edge = TRANSITIONS["machines"][name.removesuffix("Transition")]["edges"][0]
        row.update(
            before=edge["from"][0],
            after=edge["to"],
            action=edge["action"],
            evidence=[{"guard": g, "proof": HEX} for g in edge["require"]],
        )
    row.update(overrides.get(name, {}))
    return row
