from itertools import permutations

import pytest

from devharness.bio.measurement_v3.model import permutation
from devharness.custody.v3.codec import Refusal


def test_keyed_alignment() -> None:
    target = ("a", "b", "c")
    for source in permutations(target):
        assert tuple(source[i] for i in permutation(target, source)) == target
    for bad in (("a", "a", "c"), ("a", "b"), (*target, "d"), ("a", "b", "x")):
        with pytest.raises(Refusal, match="KEY_MISMATCH"):
            permutation(target, bad)


def test_all_small_independent_permutations() -> None:
    from itertools import product

    from devharness.bio.measurement_v3.model import Node, align

    from .test_admission import matrix, row

    cases = tuple(permutations(("x", "y")))
    for obs, genes, meta, lobs, lgenes in product(cases, repeat=5):
        expression = matrix(b"expr", obs, genes)
        lengths = matrix(b"length", lobs, lgenes)
        node = Node(
            name="root",
            matrix=expression,
            metadata=tuple(row(k) for k in meta),
            features=("x", "y"),
            namespace="gene",
            build="v1",
            assay="rna",
            unit="umi",
            kind="raw_integer_counts",
            scale="counts",
            lengths=lengths,
        )
        mapping = align(node)
        assert mapping.length_columns and mapping.length_rows

        def cells(rows: tuple[str, ...], cols: tuple[str, ...]) -> list[list[int]]:
            return [[int(r == "y") * 2 + int(c == "y") for c in cols] for r in rows]

        for values, i, j in (
            (cells(obs, genes), mapping.expression_rows, mapping.expression_columns),
            (cells(lobs, lgenes), mapping.length_rows, mapping.length_columns),
        ):
            assert [[values[a][b] for b in j] for a in i] == [[0, 1], [2, 3]]
        assert [meta[k] for k in mapping.metadata_rows] == ["x", "y"]
