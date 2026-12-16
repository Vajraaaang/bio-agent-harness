"""Extract exact negative inputs from literal data without loading the constructor."""

import hashlib
import json
from pathlib import Path
from typing import Any


def render() -> bytes:
    corpus = json.loads((Path(__file__).parent / "v2/literal.json").read_bytes())
    rows = []
    ids = corpus["ids"]

    def case(label: str, kind: str, code: str, **fields: Any) -> None:
        key = ids[kind]
        value = json.loads(corpus["objects"][key])
        value["payload"].update(fields)
        raw = json.dumps(value, separators=(",", ":"), sort_keys=True)
        rows.append(
            dict(
                case=label,
                control=key,
                reason=code,
                kind=kind,
                replace=fields,
                raw_sha256=hashlib.sha256(raw.encode()).hexdigest(),
            )
        )

    case(
        "Q05",
        "EnrollmentReservation",
        "UNKNOWN_HISTORY",
        account="00000000-0000-4000-8000-000000000007",
    )
    case("Q09", "Plan", "FAMILY_MISMATCH", k=20)
    case("A32", "Plan", "SCOPE_CHANGED", attempt_budget=[1, 20])
    case(
        "A08",
        "Scope",
        "WRONG_DOMAIN",
        environment=json.loads(corpus["objects"][ids["Scope"]])["payload"]["method"],
    )
    case("Q03", "CaseInventory", "INPUT_MISMATCH", length=5)
    case("A36", "Shard", "INPUT_MISMATCH", count=2)
    case("Q30", "ObservationSeal", "INPUT_MISMATCH", observations_root="0" * 64)
    case("Q30", "Judgment", "INPUT_MISMATCH", adjudication_root="0" * 64)
    case("Q24", "Plan", "SCOPE_CHANGED", phase="CALIBRATION")
    case("Q31", "Closure", "UNKNOWN_HISTORY", debit=None)
    case("S02", "Hold", "INVALID_SCHEMA", enabled=True)
    case("Q21", "Hold", "REFERENCE_MISSING", scope="0" * 64)
    case("A36", "Assessment", "UNQUALIFIED_METHODOLOGY", decision="CONFORMANT")
    return (json.dumps(rows, sort_keys=True, indent=2) + "\n").encode()


if __name__ == "__main__":
    import sys

    sys.stdout.buffer.write(render())
