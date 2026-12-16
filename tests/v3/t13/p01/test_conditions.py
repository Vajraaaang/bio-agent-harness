"""Paired study and migration controls at the original byte boundaries."""

import hashlib
import json
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction

import pytest

from devharness.bio.qualification.contracts import (
    adjust_family,
    restrict_seal,
    validate_artifact,
    validate_judgment,
    validate_plan,
)
from devharness.custody.v3.codec import Refusal

from .test_controls import cut
from .test_literal import entries
from .test_review import checked, complete
from .vectors import HERE, Corpus, h, payload, root, text, uid


def test_prior_commitment_preimages() -> None:
    data = json.loads((HERE / "literal.json").read_bytes())
    db = entries(data["objects"])
    plan = data["ids"]["Plan"]
    truth = {
        json.loads(db[k])["opportunity"]: json.loads(db[k])
        for k, v in data["roles"].items()
        if v == "Truth"
    }
    digest = hashlib.sha256()
    words = []
    for r in data["roots"]["inventory"]:
        row = r["opportunity"]
        opened = truth[row["id"]]
        stream = h(
            text([uid(2), uid(4), "DEVELOPMENT", 1, plan, row["cell"], 0, "assignment", "1"])
        )
        pre = b"devharness.qualification.draw/1\0" + hashlib.sha256(b"public").digest()
        word = int.from_bytes(
            hashlib.sha256(pre + bytes.fromhex(stream) + bytes(8)).digest()[:4], "little"
        )
        assert word % 512 == opened["mask"]
        words.append(word)
        for purpose, nonce, value in (
            ("truth", "nonce", opened),
            ("realization", "realization_nonce", row["blind_input"]),
        ):
            key = h(
                f"devharness.qualification.{purpose}/1\0".encode()
                + bytes.fromhex(opened[nonce])
                + text(value)
            )
            assert row[purpose + "_commitment"] == key
            digest.update(bytes.fromhex(key))
    assert words == [1050662485, 1549986825, 437681526, 451467824, 1611782427, 1616572573]
    assert digest.hexdigest() == "cd70aa6b07f8834242a07923cd27a1a35bf4a890aa5c1973fbe5720311d2991a"


def two_indices(attack: bool) -> Corpus:
    c = Corpus()
    c.plan["n"] = 2
    c.policy["attempts"][0]["n"] = 2
    c.approve_view(c.add("Plan", c.plan))
    c.cases()
    inv = payload(c.objects, c.ids["CaseInventory"])
    expanded = []
    index = []
    membership = []
    related = []
    prior = []
    origins = []
    for i, row in enumerate(c.rows):
        for j in (0, 1):
            r = deepcopy(row)
            u = json.loads(c.objects[r["units"]["content"]])
            origin = deepcopy(c.origins[i])
            if j:
                r.update(
                    id=uid(9000 + i),
                    index=j,
                    truth_commitment=h(text(["truth", i, j])),
                    realization_commitment=h(text(["input", i, j])),
                )
                for k, pair in enumerate(u["members"]):
                    pair.update(
                        unit=uid(100000 + 100 * i + k),
                        block=uid(200000 + 100 * i + k),
                        aliases=[uid(300000 + 100 * i + k)],
                    )
                    for m in origin["members"][2 * k : 2 * k + 2]:
                        m.update(unit=pair["unit"], block=pair["block"], donor=pair["unit"])
                        for label in ("specimen", "sample", "library"):
                            m[label] = "other-" + m[label]
                for stream in u["streams"]:
                    if not attack:
                        stream["key"] = h(
                            text(
                                [
                                    uid(2),
                                    uid(4),
                                    "DEVELOPMENT",
                                    1,
                                    inv["plan"],
                                    r["cell"],
                                    j,
                                    stream["purpose"],
                                    "1",
                                ]
                            )
                        )
                u["latent"] = [h(text(["latent", i, j]))]
                r["units"] = c.put("Units", u)
                origin.update(
                    acquisition=uid(8000 + i),
                    opportunity=r["id"],
                    latent=u["latent"],
                    innovation=u["latent"][0],
                    nuisance=h(text(["nuisance", i, j])),
                    schedule=h(text(["schedule", i, j])),
                )
            origins.append(origin)
            expanded.append(dict(plan=inv["plan"], opportunity=r))
            index.append(dict(cell=r["cell"], start=j, count=1, data=c.put("Opportunities", [r])))
            membership.append(dict(opportunity=r["id"], members=u["members"]))
            related.append(
                dict(
                    opportunity=r["id"],
                    blocks=[m["block"] for m in u["members"]],
                    latent=u["latent"],
                    related=[],
                )
            )
            prior.append(dict(opportunity=r["id"], prior="fresh", partition=inv["partition"]))
    c.origins = origins
    c.retain_lineage()
    inv.update(
        length=12,
        page_index=c.put("InventoryIndex", index),
        root=root("inventory", expanded),
        membership=c.put("Membership", membership),
        relatedness=c.put("Relatedness", related),
        prior_use=c.put("PriorUse", prior),
    )
    c.add("CaseInventory", inv)
    return c


def test_slot_reuse_and_n_two() -> None:
    first = Corpus()
    first.cases()
    c = two_indices(False)
    checked(c, "CaseInventory")
    assert first.rows[0]["units"] != c.rows[0]["units"]
    assert validate_plan(c.objects[c.ids["Plan"]], cut(c)).delta == Fraction(1, 840)
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        checked(two_indices(True), "CaseInventory")


@pytest.mark.parametrize("mode", ["STUDY", "LITERAL", "CONDITIONAL"])
def test_independently_committed_variation(mode: str) -> None:
    c = Corpus(mode=mode)
    c.cases("hidden")
    # Bring the external table commitment to the proposed schedule. Literal
    # and conditional modes still require the exact original point schedule.
    case = next(i for i, v in enumerate(c.order) if v["alternative"])
    truth = c.truth[case]
    origin = c.origins[case]
    binding = [
        truth[k]
        for k in (
            "plan",
            "cell",
            "index",
            "opportunity",
            "generator",
            "innovation",
            "nuisance",
            "nonce",
            "potential",
        )
    ]
    origin["schedule"] = h(b"devharness.qualification.schedule/2\0" + text(binding))
    c.retain_lineage()
    c.seal()
    seal = c.objects[c.ids["ObservationSeal"]]
    snap = restrict_seal(seal, cut(c))
    assert c.lineage not in dict(snap.objects)
    c.judge()

    def open_trace() -> tuple[bytes, tuple[tuple[str, bytes], ...]]:
        return c.objects[c.ids["Judgment"]], tuple(
            (k, data) for k, data in c.objects.items() if k not in dict(snap.objects)
        )

    if mode == "STUDY":
        assert validate_judgment(seal, snap, open_trace).digest == c.ids["Judgment"]
    else:
        with pytest.raises(Refusal, match="INPUT_MISMATCH"):
            validate_judgment(seal, snap, open_trace)


def test_cross_attempt_specimen_reuse() -> None:
    previous = complete()
    c = Corpus()
    c.advance(previous, uid(901))
    c.cases()

    def validate() -> None:
        snap = replace(cut(c), floors=(text(previous.floor()), text(c.floor())))
        validate_artifact(c.objects[c.ids["CaseInventory"]], snap, "CaseInventory")

    validate()
    c.origins[0]["members"][0]["specimen"] = previous.origins[-1]["members"][-1]["specimen"]
    c.retain_lineage()
    with pytest.raises(Refusal, match="UNIT_UNVERIFIED"):
        validate()


def test_unavailable_and_fitted_one_are_distinct() -> None:
    keys = tuple(h(text(i)) for i in range(5))
    p = [Fraction(1, 1024), Fraction(2, 1024), Fraction(2, 1024), Fraction(1), Fraction(1)]
    fitted = adjust_family(keys, tuple(zip(keys, p, strict=True)))
    assert fitted[3].bh == fitted[3].holm == 1
    assert float(fitted[0].bh or 0) == 0.0032552083333333335


def test_disjoint_assessor_identity() -> None:
    c = Corpus()
    policy = json.loads(c.objects[c.scope["review_policy"]["content"]])
    for role in ("worker", "journal", "source", "investigator", "developer", "officer"):
        changed = deepcopy(policy)
        principal = next(x for x in changed["directory"] if x["duty"] == role)
        principal["accountable"] = changed["assessors"][0]
        changed["directory"].sort(key=text)
        scope = c.add("Scope", dict(c.scope, review_policy=c.put("Review", changed)))
        c.policy["attempts"][0]["scope"] = scope
        with pytest.raises(Refusal, match="ROLE_CONFLICT"):
            checked(c, "Scope")
