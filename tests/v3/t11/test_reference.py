"""Independent public upstream execution and a score-equation reference for the legacy fit."""

import json
import math
from importlib.metadata import version
from typing import Any

import numpy as np
import pandas as pd
import pytest
from pydeseq2.dds import DeseqDataSet
from pydeseq2.ds import DeseqStats
from scipy.optimize import least_squares
from scipy.stats import t

from devharness.bio.kernels.nb_irls import DenseDesign, fit_statsmodels_nb
from devharness.bio.methods.bulk.fit import fit_counts
from devharness.bio.methods.registry import Method

type Matrix = np.ndarray[Any, Any]
# Deliberately non-Poisson, with crossed batch and unequal known exposures.
Y = np.array(
    [
        [9, 24, 18, 10, 84, 38, 48, 91],
        [91, 53, 43, 87, 15, 26, 9, 19],
        [45, 16, 24, 78, 59, 22, 67, 31],
    ],
    dtype=np.uint64,
).T
SIZES = np.array([1, 2, 1, 2, 2, 1, 2, 1], dtype=float)
BATCH = np.array([[1, i % 2, i // 4] for i in range(8)], dtype=float)


def upstream(y: Matrix, x: Matrix, sizes: Matrix) -> Matrix:
    assert version("pydeseq2") == "0.5.4"
    samples = [f"s{i}" for i in range(len(y))]
    counts = pd.DataFrame(y, index=samples, columns=[f"g{i}" for i in range(y.shape[1])])
    design = pd.DataFrame(x, index=samples, columns=[f"b{i}" for i in range(x.shape[1])])
    dds = DeseqDataSet(
        counts=counts,
        metadata=pd.DataFrame(index=samples),
        design=design,
        refit_cooks=False,
        n_cpus=1,
        quiet=True,
    )
    dds.obs["size_factors"] = sizes
    dds.layers["normed_counts"] = y / sizes[:, None]
    dds.var["_normed_means"] = dds.layers["normed_counts"].mean(axis=0)
    dds.fit_genewise_dispersions()
    assert dds.var["_genewise_converged"].all()
    dds.var["dispersions"] = dds.var["genewise_dispersions"]
    dds.fit_LFC()
    assert dds.var["_LFC_converged"].all()
    stats = DeseqStats(
        dds,
        contrast=np.eye(x.shape[1])[-1],
        cooks_filter=False,
        independent_filter=False,
        n_cpus=1,
        quiet=True,
    )
    stats.run_wald_test()
    return np.column_stack(
        [
            dds.var["_MoM_dispersions"],
            dds.var["dispersions"],
            dds.varm["LFC"].iloc[:, -1],
            stats.SE,
            stats.p_values,
        ]
    )


def score(x: Matrix, y: Matrix, sizes: Matrix, alpha: float) -> tuple[Matrix, Matrix]:
    def residual(beta: Matrix) -> Matrix:
        mu = sizes * np.exp(x @ beta)
        return np.asarray(x.T @ ((y - mu) / (1 + alpha * mu)))

    start = np.linalg.lstsq(x, np.log(y / sizes), rcond=None)[0]
    result = least_squares(residual, start, gtol=1e-13, ftol=1e-13, xtol=1e-13)
    assert result.success and np.max(np.abs(result.fun)) < 1e-7
    return result.x, sizes * np.exp(x @ result.x)


def legacy(y: Matrix, x: Matrix, sizes: Matrix) -> Matrix:
    h = np.eye(len(x)) - x @ np.linalg.pinv(x)
    weights = np.maximum(h.diagonal(), 0.001)
    df = len(x) - x.shape[1]
    moments = []
    for gene in y.T:
        _, mu = score(x, gene, sizes, 0.001)
        raw = ((gene - mu) @ (gene - mu) - weights @ mu) / (weights @ (mu**2))
        moments.append(min(10, max(1e-4, raw)))
    dispersions = (df * np.array(moments) + 10 * np.median(moments)) / (df + 10)
    original = fit_statsmodels_nb(DenseDesign(x), y.T, dispersions, np.log(sizes))
    assert original.converged.all()
    expected = []
    for i, (gene, alpha) in enumerate(zip(y.T, dispersions, strict=True)):
        beta, mu = score(x, gene, sizes, alpha)
        np.testing.assert_allclose(original.params[i], beta, atol=2e-4, rtol=2e-4)
        cov = np.linalg.inv(x.T @ np.diag(1 / (1 / mu + alpha)) @ x)
        se = math.sqrt(cov[-1, -1])
        expected.append([moments[i], alpha, beta[-1], se, 2 * t.sf(abs(beta[-1]) / se, df)])
    return np.asarray(expected)


def compare(method: Method, y: Matrix, x: Matrix, sizes: Matrix, observed: Matrix) -> None:
    is_legacy = method is Method.LEGACY
    reference = legacy(y, x, sizes) if is_legacy else upstream(y, x, sizes)
    np.testing.assert_allclose(
        observed, reference, atol=2e-4 if is_legacy else 1e-6, rtol=2e-4 if is_legacy else 1e-5
    )
    print(
        json.dumps(
            dict(
                method=method,
                columns=["initial", "dispersion", "effect", "se", "p"],
                maximum_absolute_errors=np.max(np.abs(observed - reference), axis=0).tolist(),
                observed=observed.tolist(),
            ),
            allow_nan=False,
        )
    )


@pytest.mark.parametrize("method", [Method.PYDESEQ, Method.LEGACY])
@pytest.mark.parametrize("vary_batch", [False, True])
def test_independent_references(method: Method, vary_batch: bool) -> None:
    x = BATCH.copy() if vary_batch else BATCH[:, [0, 2]]
    for sign in (1, -1):
        fits = fit_counts(method, Y, x, np.eye(x.shape[1])[-1], np.log(SIZES), (True,) * 3)
        observed = []
        for fit in fits:
            assert fit.status == "estimated" and fit.p is not None, fit
            diag = dict(fit.diagnostics)
            initial = "bounded" if method is Method.LEGACY else "initial"
            observed.append([diag[initial], diag["dispersion"], fit.effect, fit.se, float(fit.p)])
        table = np.array(observed, dtype=float)
        compare(method, Y, x, SIZES, table)
        assert sign * table[0, 2] > 0 and sign * table[1, 2] < 0
        x[:, -1] = 1 - x[:, -1]
