from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError

from devharness.custody.v3.checkpoints.model import Barrier
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store
from devharness.runtime.authority.policy import Port
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.storage import Queries, Query, Reattach, Scope, Source
from devharness.runtime.storage.access import Access
from devharness.runtime.storage.index import Index, Part
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..custody.fixtures import ACTOR
from ..t03.fixtures import Key
from ..t06.test_admission import Host
from .test_storage import current


def table(
    path: Path, *, data_columns: dict[str, list[int | None]] | None = None, group: int = 2
) -> tuple[Queries, Scope, Source]:
    h = Host(path)
    signer = Key(ACTOR, "coordinator")
    h.policy.trust.pins[signer.public.digest] = signer.pin
    raw = BytesIO()
    pq.write_table(
        pa.table(data_columns or {"x": [3, 9, 2, 1, 3, 7, 5], "y": list(range(7))}),
        raw,
        row_group_size=group,
    )
    data = raw.getvalue()
    h.stage(data)
    src = Source(id=uid(14), content=sha256(data).hexdigest(), size=len(data), counts=None)
    c, scope = current(h, src)

    def sign(body: str) -> bytes:
        return signer.sign("Attestation", purpose="cursor", subject=body, actor_id=ACTOR).raw

    return Queries(c, sign), scope, src


def test_project(tmp_path: Path) -> None:
    q, scope, src = table(tmp_path)
    spec = Query(fields=("x", "y"), minimum=3, limit=2)
    with q.open(scope, src, spec) as view:
        first = view.page()
        assert first.rows == ((3, 0), (3, 4)) and first.cursor
        second = view.page(first.cursor)
        assert second.rows == ((5, 6), (7, 5)) and second.cursor
        last = view.page(second.cursor)
        assert last.rows == ((9, 1),) and last.cursor is None
        with pytest.raises(Reattach):
            view.page(first.cursor[:-3] + "bbb")
        assert view.manifest.matched == 5 and view.manifest.total == "27"


def test_restart(tmp_path: Path) -> None:
    q, scope, src = table(tmp_path)
    spec = Query(fields=("x", "y"), order="descending", limit=2)

    def stop(i: int) -> None:
        if i == 2:
            raise InterruptedError

    with pytest.raises(InterruptedError), q.open(scope, src, spec, batch=1, progress=stop):
        pytest.fail("interrupted view escaped")
    db = q.coordinator.store
    resumed = Store.open(db.objects.root, db.codec, db.authority, retained=db.prefix())
    api = Queries(Coordinator(resumed, q.coordinator.policy), q.sign)
    with api.open(scope, src, spec, batch=2) as view:
        assert view.metrics.restored == 2 and view.metrics.processed == 2
        start = view.metrics.source_bytes
        expected = [(9, 1), (7, 5), (5, 6), (3, 4), (3, 0), (2, 2), (1, 3)]
        assert [row for page in view.export() for row in page.rows] == expected
        assert view.metrics.source_bytes == start and view.metrics.page_bytes == 24 * 10
        content = view.manifest.content
        first = view.page()
        assert first.cursor
    with api.open(scope, src, spec) as warm:
        assert warm.metrics.processed == 0 and warm.metrics.merged_bytes == 0
        assert warm.manifest.content == content
        assert warm.page(first.cursor).rows == tuple(expected[2:4])
    with pytest.raises(Refusal):
        view.page()
    tmp_path.joinpath("clean").mkdir()
    other, scope, src = table(tmp_path / "clean")
    with other.open(scope, src, spec, batch=1) as fresh:
        assert fresh.manifest.content == content


@pytest.mark.parametrize("change", ["limit", "order", "fields", "minimum", "authorization"])
def test_exact_request(tmp_path: Path, change: str) -> None:
    q, scope, src = table(tmp_path)
    spec = Query(fields=("x", "y"), limit=1)
    with q.open(scope, src, spec) as view:
        token = view.page().cursor
    assert token
    if change == "authorization":
        scope = scope.model_copy(
            update={"request": scope.request.model_copy(update={"authorization_context": "c" * 64})}
        )
    else:
        updates: dict[str, object] = {
            "order": "descending",
            "limit": 2,
            "fields": ("y", "x"),
            "minimum": 3,
        }
        spec = spec.model_copy(update={change: updates[change]})
    with q.open(scope, src, spec) as view, pytest.raises(Reattach, match="CURSOR_CONFLICT"):
        view.page(token)


def test_expired(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    q, scope, src = table(tmp_path)
    with q.open(scope, src, Query(fields=("x",), limit=1)) as view:
        token = view.page().cursor
        assert token
        monkeypatch.setattr(Port, "clock", lambda self: plus(STAMP, 300))
        with pytest.raises(Reattach, match="CURSOR_EXPIRED"):
            view.page(token)


def test_current_at_page(tmp_path: Path) -> None:
    q, scope, src = table(tmp_path)
    with q.open(scope, src, Query(fields=("x",), limit=2)) as view:
        token = view.page().cursor
        c = q.coordinator
        c.execute(ACTOR, uid(777), c.revision, Barrier(correction="1" * 64, reason="2" * 64))
        with pytest.raises(Refusal, match="SCOPE_FENCED"):
            view.page(token)


def test_tamper_checkpoint(tmp_path: Path) -> None:
    q, scope, src = table(tmp_path)
    spec = Query(fields=("x",), limit=2)

    def stop(i: int) -> None:
        raise InterruptedError

    with pytest.raises(InterruptedError), q.open(scope, src, spec, progress=stop):
        pytest.fail("interrupted view escaped")
    index = Index(Access(q.coordinator, scope, src), spec)
    store = q.coordinator.store
    _, raw = store.domain_read(index.stream)
    assert raw
    file = store.objects.path / Part.model_validate_json(raw).content
    file.chmod(0o600)
    file.write_bytes(bytes(file.stat().st_size))
    file.chmod(0o400)
    with pytest.raises(Refusal), q.open(scope, src, spec):
        pytest.fail("corrupt checkpoint resumed")
    assert store.domain_read(index.stream)[0] == 1


def test_empty_and_limits(tmp_path: Path) -> None:
    q, scope, src = table(tmp_path)
    with q.open(scope, src, Query(fields=("x",), minimum=23)) as view:
        assert not view.page().rows and not view.page().cursor and view.metrics.pruned == 4
    for limit in (0, 101):
        with pytest.raises(ValidationError):
            Query(fields=("x",), limit=limit)
    with pytest.raises(ValidationError):
        Query(fields=("/tmp/raw",))
    for fields in (("x", "x"), ("z",)):
        with pytest.raises(Refusal), q.open(scope, src, Query(fields=fields)):
            pytest.fail("accepted invalid projection")


@pytest.mark.parametrize("stop", ["revoke", "close"])
def test_suspended_export(tmp_path: Path, stop: str) -> None:
    q, scope, src = table(tmp_path)
    with q.open(scope, src, Query(fields=("x", "y"), limit=4)) as view:
        it = view.export()
        first = next(it)
        if stop == "revoke":
            c = q.coordinator
            c.execute(ACTOR, uid(775), c.revision, Barrier(correction="5" * 64, reason="6" * 64))
            with pytest.raises(Refusal, match="SCOPE_FENCED"):
                next(it)
    if stop == "close":
        with pytest.raises(Refusal, match="STALE_REVISION"):
            next(it)
    assert first.rows == ((1, 3), (2, 2), (3, 0), (3, 4))
    assert view.metrics.page_bytes == 4 * 24
