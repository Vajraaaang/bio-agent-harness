"""R00/1 trace gate. Originals are inert bytes, never an execution or approval path."""

import ast
import gzip
import json
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BASE = "ab23fc4bebf214a931be164196b37ae8140dd80c"
ARCHIVE = "72db963657191834c44138ca13daad7c7e9bef71ffb9d9d593fb75bc5ed04ceb"
FAILURES = "3f3192fc53bc85adf478bbf52b491e17492056c9df76f832e50673768d466a53"


def _tests(source: str) -> set[str]:
    return {
        node.name
        for node in ast.parse(source).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    }


def test_retirement_preserves_originals_and_successor_inventory() -> None:
    raw = Path(__file__).with_name("originals.json.gz").read_bytes()
    assert sha256(raw).hexdigest() == ARCHIVE
    archive = json.loads(gzip.decompress(raw))
    files = archive["files"]
    sources: dict[str, str] = archive["sources"]
    assert set(files) == {
        BASE,
        "bda2646d64f5199b1f97c0e24b139dcacf811b5b",
        "523640030832da4dd2a3e261ad1404fe3ee6a1ed",
        "ccd7b34c991e4dad7bd3d7e82b283de3119b4be8",
        "b855e83a6683aa6e90a39e908272dad53955f8b2",
    }
    assert set(sources) == {key for group in files.values() for key in group.values()}
    for key, source in sources.items():
        assert sha256(source.encode()).hexdigest() == key
    # Pending corrective branches have their own tests. Require them when that
    # branch is present. This gate never imports or executes historical code.
    active: dict[str, set[str]] = {}
    for revision, paths in files.items():
        for rel, key in paths.items():
            path = ROOT / rel
            if not (rel.startswith("tests/") and path.name.startswith("test_")):
                continue
            if revision != BASE and not path.exists() and rel not in files[BASE]:
                continue
            assert path.is_file(), rel
            active[rel] = _tests(path.read_text(encoding="utf-8"))
            assert not _tests(sources[key]) - active[rel], (rel, revision)
    cases = archive["ordinary_failures"]
    assert len(set(cases)) == len(cases) == 31
    assert sha256("\n".join(cases).encode()).hexdigest() == FAILURES
    for item in cases:
        module, name = item.split("::")
        assert name.partition("[")[0] in active[module.replace(".", "/") + ".py"]


def test_retirement_does_not_replace_the_signed_original_or_relax_eval_floors() -> None:
    from evals.bounds import EvalBounds

    manifest = ROOT / "src/devharness/bio/calibration/manifests.json"
    assert sha256(manifest.read_bytes()).hexdigest() == (
        "94b97b54ce7ccecffa73a285a195199d2018828e23669b73677923f96c2dfc38"
    )
    bounds = EvalBounds()
    assert bounds.min_power >= 0.70
    assert bounds.max_null_fpr <= 0.08
    assert bounds.max_fdr <= 0.12
    assert bounds.max_condition_number <= 1000
    assert bounds.clinical_release_allowed is False
