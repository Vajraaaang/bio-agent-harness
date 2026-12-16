"""Audit obligations and frozen reviewer inputs. This test cannot establish conformance."""

import re
from hashlib import sha256
from pathlib import Path

WAVE = Path(__file__).resolve().parents[2] / "docs" / "v3" / "wave7"
REGISTER = WAVE / "corrective"
CONTROL = REGISTER / "controls"
REQUIRED = {
    f"P{severity}-{index:02}"
    for severity, count in enumerate((8, 16, 11))
    for index in range(1, count + 1)
}


# Original C01/C02 commitments at 62631e54190a7271b2644c61ade25c12468c8c98.
# Later dispositions are append-only records, separate from the frozen baseline.
PINS = {
    "REGISTER.md": "225d79dd1a34cb4307f68a3948640ad10330153085491a64d324e4854de921a0",
    "controls/README.md": "a0cae3587a41a93f915c4ca485117d9a7d66775ac6db78293beae4c55695b571",
    "antigravity.txt": "12551e7c9142eb363ac2c3678303875578493fb6739b1118e2a64a034544a5b9",
}
# Additional consumers exercise integration without owning a correction.
CONSUMERS = {
    "01": [],
    "02": ["P1-01", "P1-09", "P1-10"],
    "03": [],
    "04": ["P0-06", "P0-07", "P0-08", "P1-06", "P2-02", "P2-03"],
    "05": ["P0-04", "P0-05", "P1-01", "P1-15"],
    "06": ["P1-01", "P1-04", "P1-05", "P1-13", "P1-14"],
    "07": ["P1-12", "P1-16", "P2-05"],
    "08": ["P0-03", "P0-04", "P0-05", "P1-01", "P1-04", "P1-07", "P1-08", "P1-09"],
    "09": [
        "P0-01",
        "P0-02",
        "P0-03",
        "P0-04",
        "P0-05",
        "P1-02",
        "P1-05",
        "P1-06",
        "P1-10",
        "P1-13",
        "P1-14",
        "P2-09",
        "P2-11",
    ],
}


def freeze_check(root: Path) -> None:
    for name, digest in PINS.items():
        assert sha256((root / name).read_bytes()).hexdigest() == digest, name


def test_closure_of_public_freeze() -> None:
    freeze_check(REGISTER)


def test_register_and_owner_coverage() -> None:
    source = (REGISTER / "REGISTER.md").read_text(encoding="utf-8")
    sections = re.split(r"^## (P\d-\d\d) · ", source, flags=re.M)[1:]
    keys = sections[::2]
    assert len(keys) == len(set(keys)) and REQUIRED <= set(keys)
    handoffs = {
        f"{i:02}": (WAVE / "handoffs" / f"T13-{i:02}.md").read_text(encoding="utf-8")
        for i in range(1, 10)
    }
    expected = {owner: set(extra) for owner, extra in CONSUMERS.items()}
    for key, body in zip(keys, sections[1::2], strict=True):
        fields = re.findall(r"^- \*\*(.+?)\*\* — (.+)$", body, re.M)
        record = dict(fields)
        assert len(fields) == len(record) and all(v.strip() for v in record.values()), key
        assert {
            "Evidence and consequences",
            "Source",
            "Owner and dependencies",
            "Required disposition",
            "Permanent matched test",
            "Prior verification gap",
        } <= record.keys(), key
        assigned = re.findall(r"\b0[1-9]\b", record["Owner and dependencies"])
        assert assigned or re.search(r"\bU0[1-5]\b", record["Owner and dependencies"]), key
        for owner in assigned:
            expected[owner].add(key)
    for owner, text in handoffs.items():
        applies = set(re.findall(r"\bP\d-\d\d\b", text))
        assert applies == expected[owner] and applies <= set(keys), owner


def test_public_vectors_match_the_independent_commitments() -> None:
    manifest = (CONTROL / "README.md").read_text(encoding="utf-8")
    rows = re.findall(
        r"^\| \[(\w+)\]\(\1\.md\) \| `([0-9a-f]{64})` \| `([0-9a-f]{64})` \|$",
        manifest,
        re.M,
    )
    assert {row[0] for row in rows} == {"numbers", "biology", "exposure", "history"}
    assert (
        len(rows) == 4 and len({h for _, public, reserved in rows for h in (public, reserved)}) == 8
    )
    for name, public, _ in rows:
        assert sha256((CONTROL / f"{name}.md").read_bytes()).hexdigest() == public, name
    assert not list(CONTROL.rglob("*.sealed"))
