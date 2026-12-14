"""Manual A17/A18 controls. Use a fresh absolute scratch path per process."""

import json
import os
import resource
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import file_digest, sha256
from pathlib import Path
from struct import Struct
from threading import Event, Thread, get_ident
from typing import Any, BinaryIO
from unittest.mock import patch

import pyarrow as pa
import pyarrow.parquet as pq

from devharness.custody.v3.authority.trust import Trust
from devharness.custody.v3.codec import canonical
from devharness.custody.v3.ledger import Prefix
from devharness.custody.v3.objects import Identity, Objects
from devharness.custody.v3.store import Store
from devharness.runtime.authority.policy import Port, Principal
from devharness.runtime.backends import Host
from devharness.runtime.backends.supervisor import alive
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.storage import Queries, Query, Scope, Source
from devharness.runtime.storage.snapshot import intake
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..custody.fixtures import ACTOR, CODEC, Double
from ..t02.test_paths import Policy
from ..t03.fixtures import DOMAIN, END, Key
from ..t06.test_admission import Host as Intake
from .test_storage import current
from .test_worker import Sized, prepare

N = 1_000_000
GROUP = 32768
QUERY = Query(fields=("value", "ordinal"), minimum=3, limit=100)


def emit(**fields: Any) -> None:
    print(json.dumps(fields, sort_keys=True, allow_nan=False), flush=True)


class Timings:
    def __init__(self) -> None:
        self.active: dict[int, int] = {}
        self.holds: list[int] = []
        self.verified = 0
        self.installed = 0

    def event(self, point: str) -> None:
        if point.startswith("locked_"):
            self.active[get_ident()] = time.perf_counter_ns()
        elif point.startswith("after_") and point.endswith("_commit"):
            self.holds.append(time.perf_counter_ns() - self.active.pop(get_ident()))

    @contextmanager
    def track(self) -> Iterator[None]:
        verify = Objects.verify
        install = Objects.install

        def checked(objects: Objects, key: str, length: int | None) -> Identity:
            assert get_ident() not in self.active
            stamp = verify(objects, key, length)
            self.verified += stamp[2]
            return stamp

        def staged(objects: Objects, source: BinaryIO, key: str, length: int) -> None:
            assert get_ident() not in self.active
            self.installed += length
            install(objects, source, key, length)

        with patch.object(Objects, "verify", checked), patch.object(Objects, "install", staged):
            yield


def generate(root: Path) -> tuple[Scope, Source, Prefix]:
    h = Intake(root)
    path = root / "input.parquet"
    schema = pa.schema([(k, pa.int64()) for k in ("ordinal", "unselected", "value")])
    with pq.ParquetWriter(path, schema, use_dictionary=False, compression="NONE") as writer:
        for start in range(0, N, GROUP):
            ids = range(start, min(N, start + GROUP))
            writer.write_table(
                pa.table(
                    {
                        "ordinal": ids,
                        "unselected": [-i for i in ids],
                        "value": [i % 1024 for i in ids],
                    }
                ),
                row_group_size=GROUP,
            )
    with path.open("rb") as file:
        source = Source(
            id=uid(4001),
            content=file_digest(file, "sha256").hexdigest(),
            size=path.stat().st_size,
            counts=None,
        )
    emit(
        source=source.model_dump(),
        query=QUERY.model_dump(),
        group=GROUP,
        fault_after=7,
        rows=N,
        format=pa.__version__,
    )
    intake(h.store, path, source.content, source.size, END)
    c, scope = current(h, source)
    return scope, source, c.store.prefix()


def reopen(root: Path, prefix: Prefix, stats: Timings) -> Queries:
    key = Key(ACTOR, "coordinator")
    policy = Port(
        root / "store",
        Principal(ACTOR, DOMAIN, "public_only", "coordinator"),
        Trust(CODEC, (key.pin,), lambda _: True),
        lambda: STAMP,
        lambda a, o, s: a == ACTOR,
        Double(),
    )
    store = Store.open(policy.root, CODEC, policy, retained=prefix, hook=stats.event)
    c = Coordinator(store, Policy())

    def sign(body: str) -> bytes:
        return key.sign("Attestation", purpose="cursor", subject=body, actor_id=ACTOR).raw

    return Queries(c, sign)


def crash(root: Path) -> None:
    scope, source, prefix = generate(root)
    stats = Timings()
    api = reopen(root, prefix, stats)

    def stop(group: int) -> None:
        if group == 7:
            snapshot = dict(
                scope=scope.model_dump(mode="json"),
                source=source.model_dump(),
                prefix=asdict(api.coordinator.store.prefix()),
            )
            (root / "cut.json").write_bytes(canonical(snapshot))
            emit(
                crash_after=group,
                holds_ns=stats.holds,
                verified=stats.verified,
                installed=stats.installed,
                rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            )
            os._exit(83)

    with stats.track(), api.open(scope, source, QUERY, batch=4096, progress=stop):
        raise AssertionError("missed interruption")


def oracle() -> tuple[str, int, int]:
    h = sha256()
    count = total = 0
    pack = Struct("<qqq").pack
    for value in range(3, 1024):
        for i in range(value, N, 1024):
            h.update(pack(value, i, i))
            total += value
            count += 1
    return h.hexdigest(), count, total


def parallel(store: Store, begin: Event) -> int:
    assert begin.wait(10)
    for i in range(40):
        store.domain_compare_exchange(ACTOR, "trial.parallel", i, canonical([i]))
        time.sleep(0.012)
    return store.domain_read("trial.parallel")[0]


def scale(root: Path) -> None:
    expected, count, total = oracle()
    emit(reference=expected, count=count, total=total)
    resume = root / "resume"
    proc = subprocess.run(
        [sys.executable, "-m", "tests.v3.t10.trial", str(resume), "crash"], timeout=150, check=False
    )
    assert proc.returncode == 83
    snapshot = json.loads((resume / "cut.json").read_bytes())
    scope = Scope.model_validate_json(canonical(snapshot["scope"]))
    source = Source.model_validate(snapshot["source"])
    stats = Timings()
    with stats.track():
        started = time.perf_counter()
        api = reopen(resume, Prefix(**snapshot["prefix"]), stats)
        with api.open(scope, source, QUERY, batch=703) as view:
            cold = time.perf_counter() - started
            assert view.manifest.content == expected and view.manifest.matched == count
            assert int(view.manifest.total) == total and view.metrics.restored == 7
            emit(
                recovery_seconds=cold, manifest=view.manifest.model_dump(), io=asdict(view.metrics)
            )
            token = None
            first_source = view.metrics.source_bytes
            before = stats.verified, stats.installed
            begin = Event()
            durations = []
            with ThreadPoolExecutor(max_workers=1) as pool:
                other = pool.submit(parallel, api.coordinator.store, begin)
                begin.set()
                ref = ((v, i) for v in range(3, 1024) for i in range(v, N, 1024))
                for _ in range(50):
                    start = time.perf_counter_ns()
                    result = view.page(token)
                    durations.append(time.perf_counter_ns() - start)
                    assert result.rows == tuple(next(ref) for _ in range(100))
                    token = result.cursor
                    assert token
                assert other.result() == 40
            assert view.metrics.source_bytes == first_source
            assert before == (stats.verified, stats.installed)
            assert view.metrics.page_bytes == 24 * (5000 + 49)
            emit(
                warm_page_ns=durations,
                io=asdict(view.metrics),
                parallel_commands=40,
                warm_verification_bytes=0,
            )
        clean = root / "clean"
        clean.mkdir()
        scope, src, prefix = generate(clean)
        assert src == source
        clean_start = time.perf_counter()
        with reopen(clean, prefix, stats).open(scope, src, QUERY, batch=8192) as fresh:
            assert fresh.manifest.content == expected and fresh.metrics.restored == 0
            assert fresh.manifest == view.manifest
            emit(clean_seconds=time.perf_counter() - clean_start, io=asdict(fresh.metrics))
    assert stats.holds and not stats.active and stats.verified >= source.size
    emit(
        holds_ns=stats.holds,
        max_writer_ms=max(stats.holds) / 1e6,
        object_verify_bytes=stats.verified,
        object_install_bytes=stats.installed,
    )


def worker(root: Path, host: Host) -> None:
    lab, runtime, t = prepare(root, host)
    assert isinstance(lab.p, Sized)
    emit(
        host=host.model_dump(),
        launch=runtime.binding,
        environment=runtime.image,
        plan=lab.spec.plan,
        attempt=t.attempt,
    )
    start = time.monotonic()
    stop = Event()

    def tick() -> None:
        while not stop.wait(0.1):
            lab.policy.now = plus(STAMP, int(time.monotonic() - start))

    ticker = Thread(target=tick)
    ticker.start()
    try:
        result = runtime.execute(t)
    finally:
        stop.set()
        ticker.join()
    elapsed = time.monotonic() - start
    emit(usage=result.model_dump(), elapsed=elapsed)
    assert result.output == sha256(bytes([1])).hexdigest()
    assert result.cleaned and result.group and not alive(result.group)
    assert (
        result.elapsed_us >= host.delay * 1e6 and host.delay <= elapsed < host.ceiling.wall_seconds
    )
    if host.delay > 120:
        assert result.heartbeats >= 6 and result.members >= 2
    lab.p.reported = host.backend
    lab.p.measured = runtime.accounting(t)
    req = lab.request(t, 0)
    assert runtime.publish(t, req, 1) == req.commit
    lab.anchor(req, 0)
    job = lab.service.status(t.task)
    assert job.anchored and not job.reserved and not runtime.holds.active()
    emit(
        winner=job.winner,
        anchored=job.anchored,
        usage_wire=lab.p.measured,
        history=len(lab.service.history(t.task)),
        prefix=asdict(lab.store.prefix()),
    )


def run(path: Path, mode: str) -> None:
    assert path.is_absolute()
    path.mkdir()
    match mode:
        case "scale":
            scale(path)
        case "crash":
            crash(path)
        case "extended":
            worker(path, Host(delay=121))
        case "R":
            worker(path, Host(language="R"))
        case "R-oci":
            worker(path, Host(language="R", backend="oci", image=sys.argv[3]))
        case _:
            raise ValueError(mode)
    usage = resource.getrusage(resource.RUSAGE_SELF)
    rss = usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    emit(
        max_rss_bytes=rss,
        cpu_seconds=usage.ru_utime + usage.ru_stime,
        input_blocks=usage.ru_inblock,
        output_blocks=usage.ru_oublock,
    )
    assert rss < 2**31


if __name__ == "__main__":
    run(Path(sys.argv[1]), sys.argv[2])
