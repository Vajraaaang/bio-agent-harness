"""Small synthetic raw-root fixtures. Identities come from a separate curated roster."""

from collections import defaultdict
from collections.abc import Hashable, Mapping
from dataclasses import dataclass

import numpy as np

from evals.reference.comparison import require_tuples

type CellKey = tuple[str, str]
type Group = tuple[str, str, str, str]  # unit, arm, time, population
type Vector = tuple[int, ...]


@dataclass(frozen=True)
class Matrix[K]:
    keys: tuple[K, ...]
    features: tuple[str, ...]
    values: tuple[Vector, ...]


def permutation[K: Hashable](source: tuple[K, ...], target: tuple[K, ...]) -> tuple[int, ...]:
    require_tuples(source, target)
    index = {k: i for i, k in enumerate(source)}
    if (
        not source
        or not all(source)
        or len(index) != len(source)
        or set(target) != index.keys()
        or len(set(target)) != len(target)
    ):
        raise ValueError("KEY_MISMATCH")
    return tuple(index[k] for k in target)


def realign[K: Hashable](
    x: Matrix[K], keys: tuple[K, ...], features: tuple[str, ...]
) -> tuple[Matrix[K], Vector, Vector]:
    require_tuples(x.values)
    require_tuples(*x.values)
    rows = permutation(x.keys, keys)
    cols = permutation(x.features, features)
    if len(x.keys) != len(x.values) or any(len(row) != len(x.features) for row in x.values):
        raise ValueError("KEY_MISMATCH")
    values = tuple(tuple(x.values[i][j] for j in cols) for i in rows)
    return Matrix(keys, features, values), rows, cols


def count(value: int) -> int:
    if type(value) is not int or not 0 <= value < 2**64:
        raise ValueError("COUNT_ANCESTRY")
    return value


@dataclass(frozen=True)
class Cell:
    library: str
    barcode: str
    population: str

    @property
    def key(self) -> CellKey:
        return self.library, self.barcode


@dataclass(frozen=True)
class Library:
    key: str
    unit: str
    block: str
    specimen: str
    arm: str
    time: str
    batch: str
    source: str = "synthetic_raw"


@dataclass(frozen=True)
class Sum:
    members: tuple[CellKey, ...]
    counts: Vector
    batch: str


def _roster(libraries: tuple[Library, ...]) -> dict[str, Library]:
    by_key = {lib.key: lib for lib in libraries}
    if not libraries or len(by_key) != len(libraries):
        raise ValueError("KEY_MISMATCH")
    specimens: dict[str, str] = {}
    units: dict[str, str] = {}
    for lib in libraries:
        if lib.source != "synthetic_raw":
            raise ValueError("COUNT_ANCESTRY")
        if (
            not all((lib.key, lib.unit, lib.block, lib.specimen, lib.time, lib.batch))
            or lib.arm not in ("control", "active")
            or specimens.setdefault(lib.specimen, lib.unit) != lib.unit
            or units.setdefault(lib.unit, lib.block) != lib.block
        ):
            raise ValueError("UNIT_UNVERIFIED")
    if len(set(units.values())) != len(units):
        raise ValueError("UNIT_UNVERIFIED")
    return by_key


def aggregate(
    x: Matrix[CellKey], cells: tuple[Cell, ...], libraries: tuple[Library, ...]
) -> dict[Group, Sum]:
    require_tuples(cells, libraries)
    roster = _roster(libraries)
    if {c.library for c in cells} != roster.keys() or not all(
        c.barcode and c.population for c in cells
    ):
        raise ValueError("KEY_MISMATCH")
    ordered = sorted(cells, key=lambda c: c.key)
    aligned, _, _ = realign(x, tuple(c.key for c in ordered), x.features)
    groups: dict[Group, list[int]] = defaultdict(list)
    for i, cell in enumerate(ordered):
        lib = roster[cell.library]
        groups[lib.unit, lib.arm, lib.time, cell.population].append(i)
    result: dict[Group, Sum] = {}
    for group, indices in groups.items():
        if len({roster[ordered[i].library].specimen for i in indices}) != 1:
            raise ValueError("UNIT_UNVERIFIED")
        batches = {roster[ordered[i].library].batch for i in indices}
        if len(batches) != 1:
            raise ValueError("DESIGN_MISMATCH")
        columns = zip(*(aligned.values[i] for i in indices), strict=True)
        sums = tuple(count(sum(map(count, column))) for column in columns)
        result[group] = Sum(tuple(ordered[i].key for i in indices), sums, batches.pop())
    return result


@dataclass(frozen=True)
class Design:
    n: int
    ordered: tuple[Group, ...]
    coefficients: tuple[str, ...]
    matrix: tuple[tuple[float, ...], ...]
    contrast: tuple[int, ...]
    rank: int
    df: int
    condition: float


def design(
    sums: Mapping[Group, Sum], units: tuple[str, ...], time: str, population: str, *, paired: bool
) -> Design:
    """Balanced fixed pairs or independent arms. Always retain varying technical batch."""
    require_tuples(units)
    if not units or not all(units) or len(set(units)) != len(units):
        raise ValueError("UNIT_UNVERIFIED")
    arms = ("control", "active")
    keys = tuple(
        (u, a, time, population) for u in units for a in arms if (u, a, time, population) in sums
    )
    selected = {k for k in sums if k[2:] == (time, population)}
    if any(sum(k[0] == u for k in keys) != (2 if paired else 1) for u in units):
        raise ValueError("PAIR_INCOMPLETE" if paired else "UNIT_UNVERIFIED")
    if selected != set(keys) or any(sum(k[1] == arm for k in keys) < 2 for arm in arms):
        raise ValueError("DESIGN_MISMATCH")
    batches = sorted({sums[k].batch for k in keys})[1:]
    base = tuple("unit:" + u for u in units) if paired else ("intercept",)
    names = (*base, *("batch:" + b for b in batches), "active-control")
    rows = []
    for k in keys:
        block = tuple(float(k[0] == u) for u in units) if paired else (1.0,)
        nuisance = tuple(float(sums[k].batch == b) for b in batches)
        rows.append((*block, *nuisance, 0.5 if k[1] == "active" else -0.5))
    matrix = np.asarray(rows)
    rank = int(np.linalg.matrix_rank(matrix))
    df = len(rows) - rank
    # Exactly orthogonal columns have equal lengths after RMS scaling.
    gram = matrix.T @ matrix
    orthogonal = np.array_equal(gram, np.diag(np.diag(gram)))
    condition = (
        1.0 if orthogonal else float(np.linalg.cond(matrix / np.sqrt(np.mean(matrix**2, axis=0))))
    )
    if rank != len(names) or df <= 0 or not condition <= 1000:
        raise ValueError("DESIGN_MISMATCH")
    return Design(
        len(units), keys, names, tuple(rows), (0,) * (rank - 1) + (1,), rank, df, condition
    )
