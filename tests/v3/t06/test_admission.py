from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from struct import pack

import pytest

from devharness.bio.measurement_v3.model import Group, Matrix, Member, Node, Observation, Plan
from devharness.custody.v3.authority.identity import Cohort
from devharness.custody.v3.authority.trust import Trust
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store
from devharness.runtime.authority.policy import Port, Principal
from devharness.runtime.storage.admission import Admission, Binding, reference, statement
from devharness.runtime.storage.snapshot import intake

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..custody.fixtures import ACTOR, CODEC, Double
from ..t03.fixtures import DOMAIN, END, PART, Key, make

ENV = "e" * 64
UNIT = uid(711)
BLOCK = uid(712)


def row(k: str) -> Observation:
    return Observation(
        key=k,
        sample=k,
        library=k,
        aliquot=None,
        specimen="one",
        unit=UNIT,
        block=BLOCK,
        arm="control",
    )


def matrix(raw: bytes, keys: tuple[str, ...], features: tuple[str, ...] = ("b", "a")) -> Matrix:
    return Matrix(
        content=sha256(raw).hexdigest(),
        size=len(raw),
        format="u64",
        layer="X",
        observations=keys,
        features=features,
    )


class Host:
    def __init__(self, tmp: Path):
        self.key = Key(uid(700), "curator")
        self.active = True
        self.policy = Port(
            tmp / "store",
            Principal(ACTOR, DOMAIN, "public_only", "coordinator"),
            Trust(CODEC, (self.key.pin,), lambda k: self.active),
            lambda: STAMP,
            lambda a, o, k: True,
            Double(),
        )
        self.store = Store.create(self.policy.root, CODEC, self.policy)
        self.api = Admission(self.store, self.policy, self)
        self.binding: Binding | None = None
        self.sources: dict[str, bytes] = {}
        self.checks = 0
        self.expire_at = 0

    def resolve(self, manifest: str) -> Binding | None:
        return self.binding

    def current(self, binding: Binding) -> bool:
        self.checks += 1
        return self.checks != self.expire_at and binding == self.binding

    def stage(self, raw: bytes) -> None:
        self.store.stage(BytesIO(raw), sha256(raw).hexdigest(), len(raw), retain_until=END)

    def root(self, name: str, values: tuple[int, ...], keys: tuple[str, ...]) -> Node:
        data = pack("<Q" + "Q" * len(values), len(keys), *values)
        return self.signed_matrix(name, data, matrix(data, keys))

    def signed_matrix(self, name: str, data: bytes, m: Matrix) -> Node:
        self.stage(data)
        keys = m.observations
        source = make(
            "SourceRecord",
            source="fixture",
            original=reference(CODEC, m).digest,
            actor_id=self.key.pin.actor,
            attribution="observed",
            recorded_at=STAMP,
        )
        self.sources[name] = source.raw
        n = Node(
            name=name,
            matrix=m,
            metadata=tuple(row(k) for k in reversed(keys)),
            features=("a", "b"),
            namespace="genes",
            build="v1",
            assay="rna",
            unit="UMI",
            kind="raw_integer_counts",
            scale="counts",
            source=source.digest,
        )
        att = self.key.sign(
            "Attestation",
            purpose="source",
            subject=statement(CODEC, n).digest,
            actor_id=self.key.pin.actor,
        )
        return n.model_copy(update=dict(attestation=att.raw.decode()))

    def approve(self, *nodes: Node) -> Plan:
        plan = Plan(version="measurement.fixture/1", environment=ENV, partition=PART, nodes=nodes)
        roots = [n for n in nodes if n.operation == "root"]
        self.binding = Binding(
            plan.digest(),
            ENV,
            "a" * 64,
            Cohort(
                PART,
                (UNIT,),
                (BLOCK,),
                tuple(dict.fromkeys(n.matrix.content for n in roots)),
                "known",
            ),
            tuple(n.digest() for n in nodes),
            tuple(n.digest() for n in nodes if n.operation != "root"),
            tuple(self.sources[n.name] for n in roots),
        )
        return plan


def group(output: str, *pairs: tuple[str, str]) -> Group:
    return Group(output=output, members=tuple(Member(parent=p, observation=k) for p, k in pairs))


def derived(n: Node, *groups: Group) -> Node:
    return n.model_copy(
        update=dict(
            operation="sum",
            source=None,
            attestation=None,
            kind="count_preserving_aggregate",
            groups=groups,
            parents=("left", "right"),
        )
    )


def test_sum_restart_and_revocation(tmp_path: Path) -> None:
    h = Host(tmp_path)
    left = h.root("left", (2, 3), ("x",))
    right = h.root("right", (4, 6), ("y",))
    out = derived(h.root("total", (6, 9), ("z",)), group("z", ("left", "x"), ("right", "y")))
    raw = h.approve(left, right, out).encode()
    proof = h.api.admit(raw, END)
    assert proof.refusal is None and len(proof.signed_sources) == 2
    reopened = Store.open(h.policy.root, CODEC, h.policy, retained=h.store.prefix())
    api = Admission(reopened, h.policy, h)
    assert next(api.history())[1].proof == proof.digest()
    with api.pages(1, raw) as read:
        assert read(0, 1)[0].values.tolist() == [[6, 9]]
        with pytest.raises(Refusal):
            read(0, 101)
        h.active = False
        with pytest.raises(Refusal):
            read(0, 1)
    assert api.admit(raw, END).refusal == "REVOKED"


@pytest.mark.parametrize(
    "bad",
    [
        "unknown",
        "continuous_normalized",
        "imputed",
        "expected_counts",
        "ambient_adjusted",
        "length_scaled_abundance",
        "rounded",
        "missing",
        "layer",
        "sum",
        "member",
        "overflow",
        "scale",
        "parent",
        "authority",
    ],
)
def test_taint_persists(tmp_path: Path, bad: str) -> None:
    h = Host(tmp_path)
    a = h.root("left", (2**64 - 1 if bad == "overflow" else 2, 3), ("x",))
    b = h.root("right", (4, 6), ("y",))
    c = derived(
        h.root("total", (7 if bad == "sum" else 6, 9), ("z",)),
        group("z", ("left", "x"), ("right", "y") if bad != "member" else ("left", "x")),
    )
    if bad == "missing":
        b = b.model_copy(update=dict(attestation=None))
    elif bad == "rounded":
        b = b.model_copy(update=dict(scale="rounded"))
    elif bad == "layer":
        b = b.model_copy(update=dict(matrix=b.matrix.model_copy(update=dict(layer="other"))))
    elif bad == "parent":
        c = c.model_copy(update=dict(parents=("left",)))
    elif bad not in {"sum", "member", "overflow", "scale", "authority"}:
        b = b.model_copy(update=dict(kind=bad))
    copy = c.model_copy(
        update=dict(
            name="copy", operation="copy", parents=("total",), groups=(group("z", ("total", "z")),)
        )
    )
    plan = h.approve(a, b, c, copy)
    assert h.binding
    if bad == "scale":
        h.binding = replace(h.binding, scales=None)
    if bad == "authority":
        h.binding = replace(h.binding, membership=None)
    proof = h.api.admit(plan.encode(), END)
    assert proof.refusal and proof.audits[0].compatible()
    assert next(h.api.history())[1].refusal == proof.refusal
    with pytest.raises(Refusal), h.api.pages(1, plan.encode()):
        pytest.fail("reused a tainted copy")


def test_metadata_lengths_and_identity(tmp_path: Path) -> None:
    h = Host(tmp_path)
    root = h.root("root", (1, 2, 3, 4), ("y", "x"))
    lengths = pack("<5Q", 2, 11, 12, 13, 14)
    h.stage(lengths)
    n = root.model_copy(update=dict(lengths=matrix(lengths, ("x", "y"), ("a", "b"))))
    plan = h.approve(n)
    proof = h.api.admit(plan.encode(), END)
    assert proof.refusal is None
    axes = proof.alignments[0]
    assert axes.length_rows == axes.length_columns == axes.metadata_rows == (0, 1)
    assert axes.expression_rows == axes.expression_columns == (1, 0)
    assert h.binding
    h.binding = replace(h.binding, cohort=None)
    assert h.api.admit(plan.encode(), END).refusal == "UNIT_UNVERIFIED"
    for change in (dict(pool=("one", "two")), dict(unit="E9_batch1"), dict(library="y")):
        bad = n.model_copy(update=dict(metadata=(row("x").model_copy(update=change), row("y"))))
        assert h.api.admit(h.approve(bad).encode(), END).refusal
    for keys in (("x", "x"), ("x",), ("x", "q"), ("x", "y", "z")):
        assert n.lengths
        bad = n.model_copy(update=dict(lengths=n.lengths.model_copy(update=dict(features=keys))))
        assert h.api.admit(h.approve(bad).encode(), END).refusal == "KEY_MISMATCH"


def test_immutable_and_fenced(tmp_path: Path) -> None:
    h = Host(tmp_path)
    n = h.root("root", (4, 3), ("x",))
    plan = h.approve(n)
    source = tmp_path / "input"
    source.write_bytes(pack("<3Q", 1, 4, 3))
    intake(h.store, source, n.matrix.content, 24, END)
    source.write_bytes(pack("<3Q", 1, 5, 4))
    with pytest.raises(Refusal):
        intake(h.store, source, n.matrix.content, 24, END)
    h.expire_at = 2
    with pytest.raises(Refusal):
        h.api.admit(plan.encode(), END)
    assert not list(h.api.history())
    h.expire_at = 0
    assert h.api.admit(plan.encode(), END).refusal is None
    with h.api.pages(1, plan.encode()) as page:
        assert page(0, 1)[0].values.tolist() == [[4, 3]]
    for changed in (
        plan.model_copy(update=dict(environment="b" * 64)),
        plan.model_copy(update=dict(nodes=(n.model_copy(update=dict(metadata=(row("fake"),))),))),
    ):
        assert h.api.admit(changed.encode(), END).refusal
    h.binding = None
    assert h.api.admit(plan.encode(), END).refusal == "UNIT_UNVERIFIED"


def test_subset_merge_and_shuffled_copy(tmp_path: Path) -> None:
    h = Host(tmp_path)
    left = h.root("left", (2, 3, 7, 9), ("x", "unused"))
    subset = derived(h.root("subset", (2, 3), ("x",)), group("x", ("left", "x"))).model_copy(
        update=dict(operation="subset", parents=("left",))
    )
    right = h.root("right", (4, 6), ("y",))
    merge = derived(
        h.root("merged", (4, 6, 2, 3), ("y", "x")),
        group("y", ("right", "y")),
        group("x", ("subset", "x")),
    ).model_copy(update=dict(operation="merge", parents=("subset", "right")))
    copy = derived(
        h.root("copy", (3, 2, 6, 4), ("x", "y")),
        group("x", ("merged", "x")),
        group("y", ("merged", "y")),
    ).model_copy(update=dict(operation="copy", parents=("merged",)))
    copy = copy.model_copy(
        update=dict(matrix=copy.matrix.model_copy(update=dict(features=("a", "b"))))
    )
    nodes = (left, subset, right, merge, copy)
    assert h.api.admit(h.approve(*nodes).encode(), END).refusal is None
    # A change of scale on any ancestor invalidates the exact same final bytes.
    for index, n in enumerate(nodes):
        changed = n.model_copy(update=dict(scale="log1p"))
        proof = h.api.admit(h.approve(*nodes[:index], changed, *nodes[index + 1 :]).encode(), END)
        assert proof.refusal == "COUNT_ANCESTRY" and all(a.compatible() for a in proof.audits)


def test_independent_membership_and_scale(tmp_path: Path) -> None:
    h = Host(tmp_path)
    a = h.root("left", (2, 3), ("x",))
    b = h.root("right", (4, 6), ("y",))
    c = derived(h.root("total", (6, 9), ("z",)), group("z", ("left", "x"), ("right", "y")))
    plan = h.approve(a, b, c)
    assert h.binding
    good = h.binding
    for changed in (
        replace(good, scales=(a.digest(), b.digest())),
        replace(good, membership=(a.digest(),)),
        replace(good, environment="c" * 64),
        replace(good, sources=good.sources[::-1]),
    ):
        h.binding = changed
        assert h.api.admit(plan.encode(), END).refusal
    h.binding = good
    assert h.api.admit(plan.encode(), END).refusal is None


def test_same_leaf_via_two_paths(tmp_path: Path) -> None:
    h = Host(tmp_path)
    root = h.root("root", (2, 3), ("x",))
    left = derived(root, group("x", ("root", "x"))).model_copy(
        update=dict(operation="copy", name="left", parents=("root",))
    )
    right = left.model_copy(update=dict(name="right"))
    out = derived(h.root("total", (4, 6), ("z",)), group("z", ("left", "x"), ("right", "x")))
    proof = h.api.admit(h.approve(root, left, right, out).encode(), END)
    assert proof.refusal == "COUNT_ANCESTRY"


def test_rollback_on_interruption(tmp_path: Path) -> None:
    h = Host(tmp_path)
    plan = h.approve(h.root("x", (2, 3), ("x",)))

    # Failure at the last current comparison rolls back even after journal append.
    def interrupt(binding: Binding) -> bool:
        h.checks += 1
        if h.checks == 2:
            raise InterruptedError
        return binding == h.binding

    class Interrupted:
        def resolve(self, manifest: str) -> Binding | None:
            return h.resolve(manifest)

        def current(self, binding: Binding) -> bool:
            return interrupt(binding)

    with pytest.raises(InterruptedError):
        Admission(h.store, h.policy, Interrupted()).admit(plan.encode(), END)
    resumed = Admission(
        Store.open(h.policy.root, CODEC, h.policy, retained=h.store.prefix()), h.policy, h
    )
    assert not list(resumed.history())
    assert resumed.admit(plan.encode(), END).refusal is None
    assert len(list(resumed.history())) == 1


def test_collect_after_staging_expiry(tmp_path: Path) -> None:
    h = Host(tmp_path)
    root = h.root("left", (5, 6), ("x",))
    raw = h.approve(root).encode()
    accepted = h.api.admit(raw, END)
    assert accepted.refusal is None
    bad = h.root("right", (7, 8), ("y",)).model_copy(update=dict(scale="rounded"))
    refused = h.api.admit(h.approve(bad).encode(), END)
    assert refused.refusal == "COUNT_ANCESTRY"
    h.stage(b"disposable")
    later = replace(h.policy, time=lambda: "2032-01-01T00:00:00.000000Z")
    collector = Store.open(later.root, CODEC, later, retained=h.store.prefix())
    assert collector.collect(collector.prefix()) == 1
    again = Store.open(later.root, CODEC, later, retained=collector.prefix())
    api = Admission(again, later, h)
    assert api.historical(1) == (Plan.read(raw), accepted)
    assert api.historical(2)[1] == refused
    for proof, node in ((accepted, root), (refused, bad)):
        assert proof.authority
        again.objects.verify(proof.authority, None)
        again.objects.verify(sha256(h.sources[node.name]).hexdigest(), None)
        for key in (proof.manifest, proof.digest(), node.matrix.content):
            again.objects.verify(key, None)
