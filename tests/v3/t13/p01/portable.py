"""Public disposable capture producer. Replays T11 without recording any private key."""

import base64
import gzip
import tempfile
from pathlib import Path

from devharness.bio.qualification.contracts import (
    Snapshot,
    restrict_seal,
    validate_artifact,
    validate_seal,
)
from devharness.bio.qualification.contracts.validation import resolve

from ...custody.test_codec import CONTEXT, PIN
from ...t06.test_admission import Host
from .test_capture import live
from .vectors import Corpus, Row, h, text


def completed(root: Path) -> Corpus:
    host = Host(root.resolve())
    c, _, _ = live(root, True, existing=host, all_completed=True)
    c.actuals[0] = c.actual
    c.actual = {}
    for i in range(1, 6):
        live(root, True, existing=host, series=c, index=i)
    c.seal()
    c.judge()
    c.assess()
    c.close()
    return c


def snapshot(c: Corpus) -> Snapshot:
    return Snapshot(
        CONTEXT,
        PIN,
        text(c.policy),
        tuple(c.objects.items()),
        tuple(c.host_rows),
        (text(c.floor()),),
        tuple(c.host_subjects.values()),
    )


def transport(c: Corpus) -> Row:
    snap = snapshot(c)
    graph, held = resolve(c.objects[c.ids["Hold"]], "Hold", snap)
    assert not held.payload["enabled"]
    seal = c.objects[c.ids["ObservationSeal"]]
    limited = restrict_seal(seal, snap)
    validate_seal(seal, limited)
    assert (
        validate_artifact(c.objects[c.ids["Assessment"]], snap, "Assessment").payload["decision"]
        == "HOLD"
    )
    originals = {k: base64.b64encode(c.objects[k]).decode() for k in sorted(graph.used)}
    return dict(
        objects=originals,
        view=c.view(),
        policy=c.policy,
        floor=c.floor(),
        subjects=[x.decode() for x in c.host_subjects.values()],
        journal=[[i, a, v.decode()] for i, a, v in c.host_rows],
        ids={k: v for k, v in c.ids.items() if v in originals},
        pre_open=sorted(dict(limited.objects)),
        table=h(
            (Path(__file__).parents[4] / "docs/v3/tasks/T13/01/v2/formats.json")
            .read_bytes()
            .rstrip()
        ),
    )


if __name__ == "__main__":
    import sys

    with tempfile.TemporaryDirectory() as temp:
        packet = transport(completed(Path(temp)))
        sys.stdout.buffer.write(gzip.compress(text(packet), mtime=0))
