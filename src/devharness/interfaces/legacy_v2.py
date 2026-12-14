"""Isolated, local historical metadata. No daemon, execution or migration command."""

import json
import sys
from pathlib import Path

from devharness.custody.legacy_v2.package import inspect_package
from devharness.custody.legacy_v2.reader import inspect_archive
from devharness.custody.v3.codec import Fields, Refusal


def summary(args: list[str]) -> Fields:
    result: Fields = dict(
        version="legacy.report/1",
        clinical_release_allowed=False,
        replayable=False,
        exposure="unknown",
        scientific_qualification="NOT_EVALUATED",
    )
    try:
        match args:
            case ["archive", path, scratch]:
                a = inspect_archive(Path(path), Path(scratch))
                verified = sum(status.startswith("verified") for _, status in a.signatures)
                result.update(
                    status="historical",
                    events=a.events,
                    dag_status="unknown" if a.unresolved_branches else "verified",
                    unresolved_branches=len(a.unresolved_branches),
                    nodes=a.count,
                    v2_outcomes=[[s, t] for _, s, t in a.outcomes[:100]],
                    v2_aims=[[state, tier] for _, _, state, tier in a.aims[:100]],
                    stale_reviews=len(a.stale),
                    verified_signatures=verified,
                    unverified_signatures=len(a.signatures) - verified,
                    external_anchor="unverifiable",
                    truncated=max(len(a.outcomes), len(a.aims)) > 100,
                )
            case ["package", path]:
                z = inspect_package(Path(path))
                result.update(
                    status="historical",
                    bundled=z.bundled,
                    v2_tier=z.tier,
                    references=len(z.references),
                    missing=len(z.missing),
                )
            case _:
                result.update(status="UPGRADE_REQUIRED")
    except (Refusal, OSError) as exc:
        result.update(status="FORBIDDEN" if str(exc) == "FORBIDDEN" else "QUARANTINED")
    return result


def main() -> int:
    result = summary(sys.argv[1:])
    print(json.dumps(result, allow_nan=False))
    return 0 if result["status"] == "historical" else 1


if __name__ == "__main__":
    sys.exit(main())
