"""Adverse controls at the admission, consumption and result boundaries."""

import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from struct import pack
from typing import Any

import pytest

from devharness.bio.estimands.design.compiler import compile_design
from devharness.bio.estimands.evidence import AuditTrail
from devharness.bio.measurement_v3.model import Plan
from devharness.bio.methods.bulk.fit import fit_counts
from devharness.bio.methods.registry import Method
from devharness.custody.v3.checkpoints.model import Barrier
from devharness.custody.v3.codec import Refusal, canonical
from devharness.runtime.backends.expression import worker
from devharness.runtime.backends.expression.pins import LOCK, pin
from devharness.runtime.backends.expression.worker import STREAM, Trial
from devharness.runtime.storage import Cache

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR, CODEC
from ..t02.test_paths import key
from ..t03.fixtures import END
from ..t06.test_admission import Host, matrix
from ..t10.test_storage import semantics
from .fixtures import admitted, approved, case, keyed, observations


def test_pinned_catalog() -> None:
    assert sha256((Path(__file__).parents[3] / "uv.lock").read_bytes()).hexdigest() == LOCK
    identities = set()
    for method in Method:
        fixed = pin(CODEC, method)
        m = fixed.registration
        assert m.identity.payload["environment_digest"] == fixed.environment
        assert m.manifest.payload == m.identity.payload | {"qualification_manifests": []}
        assert m.identity.payload["method_id"] == method.value
        identities.add(m.identity.digest)
    assert len(identities) == 3


def test_a01_lengths_and_bad_keys(tmp_path: Path) -> None:
    host = Host(tmp_path)
    rows = observations(False, False, False)
    root = keyed(host, "root", rows, ("a", "b"), tuple((i + 1, i + 2) for i in range(8)), True)
    pins = pin(CODEC, Method.LEGACY)
    row_order = (3, 0, 1, 2, 4, 6, 7, 5)
    values = tuple(n for i in row_order for n in (100 + i, 200 + i))
    raw = pack("<17Q", 8, *values)
    host.stage(raw)
    lengths = matrix(raw, tuple(rows[i].key for i in row_order), ("a", "b"))
    node = root.model_copy(update=dict(lengths=lengths))
    source, _ = admitted(host, (node,), pins)
    _, proof = host.api.historical(1)
    axes = proof.alignments[0]
    assert axes.expression_rows == tuple(reversed(range(8)))
    assert axes.metadata_rows == (7, 0, 1, 2, 3, 4, 5, 6)
    assert axes.expression_columns == (1, 0)
    assert axes.length_columns == (0, 1)
    assert axes.length_rows == tuple(row_order.index(i) for i in range(8))
    with pytest.raises(Refusal, match="UNSUPPORTED_DESIGN"):
        source.read(CODEC, AuditTrail("a" * 64))
    for changed in (("a", "a"), ("a",), ("a", "b "), ("b", "alias")):
        bad = node.model_copy(
            update=dict(lengths=lengths.model_copy(update=dict(features=changed)))
        )
        invalid = approved(host, (bad,), pins)
        assert host.api.admit(invalid.encode(), END).refusal == "KEY_MISMATCH"
    for metadata in (rows[:-1], (*rows[:-1], rows[0])):
        invalid = approved(host, (root.model_copy(update=dict(metadata=metadata)),), pins)
        assert host.api.admit(invalid.encode(), END).refusal == "KEY_MISMATCH"
    assert host.store.domain_read(STREAM)[0] == 0


@pytest.mark.parametrize("bad", ["UNKNOWN", "rounded", "continuous_normalized"])
def test_a04_taint_survives_same_bytes_and_cached_sum(tmp_path: Path, bad: str) -> None:
    c = case(tmp_path)
    h = c.live.host
    api = c.worker
    frozen = compile_design(CODEC, c.live, c.request.encode())
    cache = Cache(api.cache.c, h.api)
    sem = semantics().model_copy(update=dict(environment=frozen.inputs.environment))
    first = cache.reduce(api.scope, api.artifact, sem, uid(71))
    assert not first.hit and cache.reduce(api.scope, api.artifact, sem, uid(72)).hit
    original = Plan.read(c.live.snapshot.admission.manifest)
    root, total = original.nodes
    change = {"kind": "unknown" if bad == "UNKNOWN" else bad}
    if bad == "rounded":
        change = {"scale": "rounded"}
    tainted = root.model_copy(update=change)
    plan = approved(h, (tainted, total), pin(CODEC, c.method))
    proof = h.api.admit(plan.encode(), END)
    assert proof.refusal == "COUNT_ANCESTRY" and all(a.compatible() for a in proof.audits)
    with pytest.raises(Refusal):
        api.counts(
            Trial(c.method, frozen.digest), c.live, c.request.encode(), frozen.inputs.encode()
        )
    with pytest.raises(Refusal):
        cache.reduce(api.scope, api.artifact, sem, uid(73))
    assert h.store.domain_read(STREAM)[0] == 0


def test_a02_alias_and_repeated_libraries(tmp_path: Path) -> None:
    with pytest.raises(Refusal, match="NOT_ESTIMABLE"):
        case(tmp_path / "alias", alias=True).run()
    c = case(tmp_path / "repeats")
    root = Plan.read(c.live.snapshot.admission.manifest).nodes[0]
    host = Host(tmp_path)
    raw = (c.live.host.store.objects.path / root.matrix.content).read_bytes()
    signed = host.signed_matrix(root.name, raw, root.matrix)
    changed = signed.model_copy(update=dict(metadata=root.metadata, features=root.features))
    source, _ = admitted(host, (changed,), pin(CODEC, c.method))
    c.live.snapshot = replace(c.live.snapshot, admission=source)
    c.live.host = host
    req = c.request.model_copy(update=dict(source=c.live.snapshot.digest()))
    with pytest.raises(Refusal, match="UNIT_UNVERIFIED"):
        compile_design(CODEC, c.live, req.encode())


def test_a14b_partial_and_changed_selectors(tmp_path: Path) -> None:
    c = case(tmp_path, cells=True)
    q = c.request.question
    assert q.selector and c.roster
    for name, value in [("annotation", None), ("population", None), ("population", "Q")]:
        selector = q.selector.model_copy(update={name: value})
        req = c.request.model_copy(
            update=dict(question=q.model_copy(update=dict(selector=selector)))
        )
        with pytest.raises(Refusal, match="DESIGN_MISMATCH"):
            c.worker.counts(Trial(c.method, "a" * 64, c.roster), c.live, req.encode(), b"")
    c.roster = c.roster.model_copy(update=dict(groups=c.roster.groups[:-1]))
    with pytest.raises(Refusal, match="DESIGN_MISMATCH"):
        c.run()
    assert c.live.host.store.domain_read(STREAM)[0] == 0


@pytest.mark.parametrize(
    "bad", ["x", "c", "membership", "log_offsets", "features", "excluded", "method"]
)
def test_a13_actual_input_substitution(tmp_path: Path, bad: str) -> None:
    c = case(tmp_path)
    req = c.request.encode()
    design = compile_design(CODEC, c.live, req)
    body = json.loads(design.inputs.encode())
    body[bad] = ["replacement"]
    with pytest.raises(Refusal, match="DESIGN_MISMATCH"):
        c.worker.counts(Trial(c.method, design.digest), c.live, req, canonical(body))
    assert c.live.host.store.domain_read(STREAM)[0] == 0


def test_a13_unapproved_methods_and_tests(tmp_path: Path) -> None:
    c = case(tmp_path)
    req = c.request.encode()
    d = compile_design(CODEC, c.live, req)
    for method in (Method.PYDESEQ, Method.FISHER):
        with pytest.raises(Refusal, match="INVALID_PROCEDURE"):
            c.worker.counts(Trial(method, d.digest), c.live, req, d.inputs.encode())
    with pytest.raises(Refusal, match="INVALID_SCHEMA"):
        c.worker.counts(
            Trial(c.method, d.digest),
            c.live,
            req.replace(b"wald", b"likelihood_ratio"),
            d.inputs.encode(),
        )
    assert c.live.host.store.domain_read(STREAM)[0] == 0


def test_correction_during_fit_fences_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = case(tmp_path)
    coordinator = c.worker.cache.c
    original = fit_counts

    def corrected(*args: Any) -> object:
        coordinator.execute(
            ACTOR,
            uid(550),
            coordinator.revision,
            Barrier(correction=key("correction"), reason=key("changed")),
        )
        return original(*args)

    monkeypatch.setattr(worker, "fit_counts", corrected)
    with pytest.raises(Refusal):
        c.run()
    states = [json.loads(b)["state"] for _, _, b in c.live.host.store.domain_history(STREAM, 0)]
    assert states == ["started", "refused"]


def test_a04_second_parent_and_lineage_after_admission(tmp_path: Path) -> None:
    from ..t06.test_admission import group

    host = Host(tmp_path)
    rows = observations(False, False, False)
    left = keyed(host, "left", rows, ("a", "b"), tuple((i, 1) for i in range(8)))
    right_rows = tuple(
        r.model_copy(update=dict(key="r" + r.key, library="r" + r.key)) for r in rows
    )
    right = keyed(host, "right", right_rows, ("a", "b"), tuple((1, i) for i in range(8)))
    target = keyed(host, "out", rows, ("a", "b"), tuple((i + 1, i + 1) for i in range(8)))
    target = target.model_copy(
        update=dict(
            kind="count_preserving_aggregate",
            operation="sum",
            parents=("left", "right"),
            source=None,
            attestation=None,
            groups=tuple(group(r.key, ("left", r.key), ("right", "r" + r.key)) for r in rows),
        )
    )
    pins = pin(CODEC, Method.LEGACY)
    _, api = admitted(host, (left, right, target), pins)
    bad = right.model_copy(update={"kind": "continuous_normalized"})
    proof = host.api.admit(approved(host, (left, bad, target), pins).encode(), END)
    assert proof.refusal == "COUNT_ANCESTRY" and all(a.compatible() for a in proof.audits)
    sem = semantics().model_copy(update=dict(environment=pins.environment))
    with pytest.raises(Refusal):
        api.cache.reduce(api.scope, api.artifact, sem, uid(831))


def test_a04_recheck_exact_root_and_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devharness.runtime.backends.expression import pins

    c = case(tmp_path)
    with monkeypatch.context() as m:
        m.setattr(pins, "UPSTREAM", "0" * 64)
        with pytest.raises(Refusal, match="INPUT_MISMATCH"):
            c.run()
    host = c.live.host
    root = Plan.read(c.live.snapshot.admission.manifest).nodes[0]
    path = host.store.objects.path / root.matrix.content
    path.chmod(0o600)
    path.write_bytes(bytes(root.matrix.size))
    path.chmod(0o400)
    with pytest.raises(Refusal):
        c.run()
    assert host.store.domain_read(STREAM)[0] == 0
