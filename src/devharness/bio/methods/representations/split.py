"""Bounded research thinning of admitted raw cell counts, with no inferential exemption."""

from collections.abc import Iterator
from hashlib import sha256
from math import sqrt
from typing import Literal

import numpy as np

from devharness.bio.estimands.evidence import Builder
from devharness.bio.measurement_v3.model import Frozen, Indices, Keys
from devharness.custody.v3.codec import Codec, canonical, require

from .inputs import Cell, Data, Host, Study, current, load
from .lineage import ancestry, union
from .protocol import register


class Row(Frozen):
    key: str
    unit: str
    unsplit_state: str
    source: str
    first: Indices
    second: Indices


class Diagnostic(Frozen):
    total: int
    first: int
    deviation: float


class Page(Frozen):
    version: Literal["representations.split/1"] = "representations.split/1"
    method: Literal["PCG64_binomial_half"] = "PCG64_binomial_half"
    clinical_release_allowed: Literal[False] = False
    independent: Literal[False] = False
    split_exemption: Literal[False] = False
    poisson_assumption: Literal["UNVERIFIED"] = "UNVERIFIED"
    freeze: str
    design: str
    offset: int
    observations: int
    features: Keys
    partition: str
    label_source: str
    partitions: Keys
    derivatives: Keys
    sources: Keys
    prior: Keys
    diagnostic: Diagnostic
    rows: tuple[Row, ...]


def _draw(seed: int, data: Data, cell: Cell) -> Row:
    key = canonical(["binomial.half/1", seed, data.partition, cell.key])
    rng = np.random.Generator(np.random.PCG64(int.from_bytes(sha256(key).digest(), "little")))
    first = tuple(int(rng.binomial(x, 0.5)) for x in cell.counts)
    second = tuple(x - y for x, y in zip(cell.counts, first, strict=True))
    require(
        all(
            a >= 0 and b >= 0 and a + b == x
            for a, b, x in zip(first, second, cell.counts, strict=True)
        ),
        "INVALID_RESULT",
    )
    panel = data.panel
    source = panel.annotation if cell.unit in panel.fit_units else panel.test_truth
    return Row(
        key=cell.key,
        unit=cell.unit,
        unsplit_state=cell.state,
        source=source,
        first=first,
        second=second,
    )


def _diagnose(seed: int, data: Data) -> Diagnostic:
    first = total = 0
    for cell in data.cells:
        first += sum(_draw(seed, data, cell).first)
        total += sum(cell.counts)
    require(total > 0 and (2 * first - total) ** 2 <= 36 * total, "INVALID_RESULT")
    return Diagnostic(total=total, first=first, deviation=(2 * first - total) / sqrt(total))


def split(codec: Codec, host: Host, retained: str, *, page_size: int = 100) -> Iterator[Page]:
    """Validate both panels before the first yield. Replay keyed draws a page at a time."""
    require(type(page_size) is int and 1 <= page_size <= 100, "RESOURCE_LIMIT")
    wire = Builder(codec)
    study = Study.read(host.current())
    frozen = register(wire, study, host)
    require(frozen.digest == retained, "INPUT_MISMATCH")
    panels = load(codec, host, study)
    lineage = ancestry(study, panels)
    current(host, study)
    diagnostics = tuple(_diagnose(study.split_seed, data) for data in panels)
    remaining = frozen.output_limit
    for data, diagnostic in zip(panels, diagnostics, strict=True):
        panel = data.panel
        closure = union(
            lineage.graph,
            (
                panel.counts,
                panel.metadata,
                panel.features,
                panel.annotation,
                panel.test_truth,
            ),
        )
        for start in range(0, len(data.cells), page_size):
            page = Page(
                freeze=retained,
                design=panel.retained,
                offset=start,
                observations=len(data.cells),
                features=data.design.features,
                partition=data.partition,
                label_source=panel.annotation,
                partitions=tuple(sorted(closure.partitions)),
                derivatives=tuple(sorted(closure.derivatives)),
                sources=tuple(sorted(closure.sources)),
                prior=tuple(sorted(closure.prior)),
                diagnostic=diagnostic,
                rows=tuple(
                    _draw(study.split_seed, data, r) for r in data.cells[start : start + page_size]
                ),
            )
            remaining -= len(page.encode())
            require(remaining >= 0, "RESOURCE_LIMIT")
            current(host, study)
            yield page
