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


def test_register_and_owner_coverage() -> None:
    source = (REGISTER / "REGISTER.md").read_text(encoding="utf-8")
    sections = re.split(r"^## (P\d-\d\d) · ", source, flags=re.M)[1:]
    keys = sections[::2]
    assert len(keys) == len(set(keys)) and REQUIRED <= set(keys)
    handoffs = {
        f"{i:02}": (WAVE / "handoffs" / f"T13-{i:02}.md").read_text(encoding="utf-8")
        for i in range(1, 10)
    }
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
            assert key in handoffs[owner], (key, owner)
    for owner, text in handoffs.items():
        applies = set(re.findall(r"\bP\d-\d\d\b", text))
        assert applies and applies <= set(keys), owner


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
