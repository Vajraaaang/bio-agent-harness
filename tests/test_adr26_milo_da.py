"""ADR-26 route, embedding-only handoff, donor null and real native solver checks."""

import os
import platform
import subprocess
from pathlib import Path

import anndata as ad
import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from rna_kernels import mounted_milo as mm
from tests.m2_wave3_runtime import available_image

ROOT = Path(__file__).resolve().parents[1]
DRIVERS = ROOT / "src/rna_kernels/r"


def _metadata(pairs):
    return pd.DataFrame(
        [(donor, group, f"s{i}") for i, (donor, group) in enumerate(pairs)],
        columns=["donor", "condition", "sample"],
    )


def _fixture(root, design=None, seed=42, with_counts=False):
    if design is None:
        design = _metadata([(f"d{i}", "a" if i % 2 else "b") for i in range(12)])
    rng = np.random.default_rng(seed)
    obs = design.iloc[np.repeat(np.arange(len(design)), 36)].copy()
    obs.index = pd.Index([f"cell_{i}" for i in range(len(obs))])
    a = ad.AnnData(
        rng.poisson(4, (len(obs), 24)) if with_counts else None,
        obs=obs,
        shape=None if with_counts else (len(obs), 0),
    )
    a.obsm["X_pca"] = rng.normal(size=(len(obs), 3))
    path = root / "fixture.h5ad"
    a.write_h5ad(path)
    return path.resolve()


def _repeated_fixture(tmp_path):
    pairs = [(f"d{i}", group) for i in range(32) for group in ("a", "b")]
    design = _metadata(pairs + pairs[:4])
    path = _fixture(tmp_path, design)
    a = ad.read_h5ad(path)
    donor = a.obs["donor"].astype(str).str[1:].astype(int).to_numpy()
    # Repeated specimens share donor variation in manifold occupancy.
    a.obsm["X_pca"][:, 0] += np.random.default_rng(9).normal(0, 2.5, 32)[donor]
    a.write_h5ad(path)
    return path


def _params(**kw):
    return dict(
        reference="a", test="b", sample_key="sample", d=3, k=15, prop=0.05, seed=3, **kw
    )


def test_fixed_and_random_designs():
    p = mm.MiloParameters.model_validate(_params())
    pairs = [(f"d{i}", group) for i in range(5) for group in ("a", "b")]
    _, paired = mm._prepare_design(_metadata(pairs), p)
    assert paired["fixed"] == ["donor", "condition"] and paired["random"] == []
    _, unbalanced = mm._prepare_design(_metadata(pairs[:-1]), p)
    assert unbalanced["random"] == ["donor"]
    mixed = _metadata(pairs)
    mixed["site"] = np.repeat(["s1", "s1", "s2", "s2", "s3"], 2)
    _, nested = mm._prepare_design(mixed, p)
    assert nested["random"] == ["site", "donor"]


def test_expression_never_accessed_by_da(tmp_path):
    import h5py

    path = _fixture(tmp_path)
    with h5py.File(path, "r+") as f:
        f["X"] = h5py.ExternalLink("inaccessible-fixture-file", "/X")
    config = mm.stage_embedding(path, mm.MiloParameters(**_params()), tmp_path)[1]
    assert config["n_samples"] == config["n_donors"] == 12
    assert sorted(pd.read_parquet(next(tmp_path.glob("emb-*.parquet"))).columns) == [
        "pc1",
        "pc2",
        "pc3",
        "sample_index",
    ]
    assert not list(tmp_path.glob("expr*"))


@pytest.mark.parametrize("update", [{"method": "normal-Wald"}, {"embedding_key": "X"}])
def test_invalid_routes(update):
    with pytest.raises(ValidationError):
        mm.MiloParameters.model_validate(_params(**update))


def test_reject_confounding_and_unbound_specimen():
    p = mm.MiloParameters(**_params())
    df = _metadata([(f"d{i}", "a" if i % 2 else "b") for i in range(8)])
    df["cov_0"] = df.condition
    with pytest.raises(ValueError, match="Rank-deficient"):
        mm._prepare_design(df, p)
    df = df.drop(columns="cov_0")
    df["sample"] = "same"
    with pytest.raises(ValueError, match="specimen"):
        mm._prepare_design(df, p)


def test_r_mirror():
    for path in DRIVERS.glob("scrna_milo*.R"):
        assert (
            path.read_bytes()
            == (ROOT / "src/devharness_server/r" / path.name).read_bytes()
        )


def _docker_runner(image, arch=None):
    if arch is None:
        arch = {"aarch64": "arm64", "x86_64": "amd64"}.get(
            platform.machine(), platform.machine()
        )

    def run(driver, scratch, *_):
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--memory",
                "4g",
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--platform",
                "linux/" + arch,
                "--cpus",
                "2",
                "-e",
                "OPENBLAS_NUM_THREADS=1",
                "-e",
                "OMP_NUM_THREADS=1",
                "-e",
                "MKL_NUM_THREADS=1",
                "-v",
                f"{scratch}:/job",
                "-v",
                f"{DRIVERS}:/drivers:ro",
                "--entrypoint",
                "Rscript",
                image,
                "--vanilla",
                "/drivers/" + driver,
                "/job",
            ],
            check=True,
        )

    return run


@pytest.mark.skipif(
    not (os.getenv("DEVHARNESS_MILO_R_IMAGE") or available_image()),
    reason="requires pinned offline Milo R runtime",
)
def test_live_milo(tmp_path, monkeypatch):
    import json

    from devbench.mcp.plot_sidecars import verify_plot_sidecar

    path = _fixture(tmp_path)
    monkeypatch.setattr(
        mm,
        "run_r",
        _docker_runner(os.getenv("DEVHARNESS_MILO_R_IMAGE") or available_image()),
    )
    files = mm.run_m2("scrna_milo_da", {"embedding": path}, _params(), tmp_path)
    result = json.loads(files["result"].read_bytes())
    assert result["test"] == "robust edgeR QL F-test"
    assert result["n_nhoods"] == len(result["rows"]) > 2
    assert result["n_donors"] == 12
    assert result["package_versions"]["miloR"] == "2.8.1"
    assert result["calibration_status"] == "uncalibrated_L1"
    verify_plot_sidecar(files["plot_sidecar"], "json")


@pytest.mark.skipif(
    not (os.getenv("DEVHARNESS_MILODE_IMAGE") or available_image()),
    reason="requires pinned offline miloDE runtime",
)
def test_live_milode(tmp_path, monkeypatch):
    import json

    path = _fixture(tmp_path, with_counts=True)
    params = dict(_params(), k=28, prop=0.08, min_count=1, min_cells_per_sample=1)
    monkeypatch.setattr(
        mm,
        "run_r",
        _docker_runner(os.getenv("DEVHARNESS_MILODE_IMAGE") or available_image()),
    )
    files = mm.run_m2(
        "scrna_milode", {"embedding": path, "expression": path}, params, tmp_path
    )
    result = json.loads(files["result"].read_bytes())
    assert result["milo_solver_mode"] == "miloDE-edgeR-QL"
    assert result["package_versions"]["miloDE"]
    assert result["n_donors"] == 12
    assert any(row["spatial_fdr"] is not None for row in result["rows"])


@pytest.mark.skipif(
    not (os.getenv("DEVHARNESS_MILO_R_IMAGE") or available_image()),
    reason="requires pinned offline Milo R runtime",
)
@pytest.mark.parametrize("glmm_solver", ["HE-NNLS", "Fisher"])
def test_live_repeated_glmm(tmp_path, monkeypatch, glmm_solver):
    import json

    path = _repeated_fixture(tmp_path)
    monkeypatch.setattr(
        mm,
        "run_r",
        _docker_runner(os.getenv("DEVHARNESS_MILO_R_IMAGE") or available_image()),
    )
    files = mm.run_m2(
        "scrna_milo_da",
        {"embedding": path},
        dict(_params(), k=130, prop=0.012, glmm_solver=glmm_solver),
        tmp_path,
    )
    result = json.loads(files["result"].read_bytes())
    assert result["milo_solver_mode"] == "NB-GLMM"
    assert result["n_donors"] == 32 and result["n_samples"] == 68
    assert all("converged" in row and "singular" in row for row in result["rows"])
    assert all(
        row["p_value"] is None
        for row in result["rows"]
        if row["singular"] or not row["converged"]
    )


def test_unavailable_package_preserves_status(tmp_path, monkeypatch):
    import json

    path = _fixture(tmp_path)

    def missing(*_):
        raise mm.SolverUnavailable("package_unavailable")

    monkeypatch.setattr(mm, "run_r", missing)
    files = mm.run_m2("scrna_milo_da", {"embedding": path}, _params(), tmp_path)
    result = json.loads(files["result"].read_bytes())
    assert result["status"] == "runtime_unavailable"
    assert not result["rows"] and result["reason"] == "package_unavailable"


def test_milode_discordant_donor_or_cell_identity_refused(tmp_path):
    path = _fixture(tmp_path, with_counts=True)
    raw = tmp_path / "raw.h5ad"
    a = ad.read_h5ad(path)
    a.obs["donor"] = a.obs["donor"].astype(str)
    a.obs.loc[a.obs.index[0], "donor"] = "discordant"
    a.write_h5ad(raw)
    with pytest.raises(ValueError, match="specimen metadata disagree"):
        mm.run_m2(
            "scrna_milode",
            {"embedding": path, "expression": raw.resolve()},
            _params(),
            tmp_path,
        )
    a.obs_names = a.obs_names[::-1]
    a.write_h5ad(raw)
    with pytest.raises(ValueError, match="identities or order differ"):
        mm.run_m2(
            "scrna_milode",
            {"embedding": path, "expression": raw.resolve()},
            _params(),
            tmp_path,
        )


@pytest.mark.skipif(
    not (os.getenv("DEVHARNESS_MILO_COMPARATOR_IMAGE") or available_image()),
    reason="requires pinned offline pertpy/pydeseq2 runtime",
)
def test_live_pertpy_e4(tmp_path):
    import json

    _fixture(tmp_path)
    source = """
from pathlib import Path
from rna_kernels.mounted_milo import run_m2
root = Path("/job")
run_m2("scrna_milo_da", {"embedding":root / "fixture.h5ad"},
       dict(reference="a", test="b", sample_key="sample", d=3, k=15,
            prop=0.05, seed=3, method="pertpy"), root)
"""
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--memory",
            "4g",
            "--cpus",
            "2",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-e",
            "NUMBA_CACHE_DIR=/tmp/pertpy-test-numba",
            "-e",
            "MPLCONFIGDIR=/tmp/pertpy-test-mpl",
            "-v",
            f"{tmp_path}:/job",
            "-v",
            f"{ROOT / 'src'}:/opt/rna/runtime:ro",
            "--entrypoint",
            "python3.13",
            os.getenv("DEVHARNESS_MILO_COMPARATOR_IMAGE") or available_image(),
            "-c",
            source,
        ],
        check=True,
    )
    r = json.loads((tmp_path / "result.json").read_bytes())
    assert r["milo_solver_mode"] == "pertpy-pydeseq2-E4"
    assert r["fdr_weighting"] == "k-distance" and r["n_estimated"] > 0


def test_retained_donor_null_bounds():
    import hashlib
    import json

    from scipy.stats import beta

    evidence = ROOT / "validation/m2-3/milo"
    if not evidence.exists():
        pytest.skip("archived validation receipts removed")
    for design in ("independent", "paired", "repeated"):
        csv = evidence / f"{design}.csv"
        frame = pd.read_csv(csv)
        summary = json.loads((evidence / f"null-{design}.json").read_bytes())
        assert hashlib.sha256(csv.read_bytes()).hexdigest() == summary["draw_sha256"]
        assert frame.study.tolist() == list(range(1, len(frame) + 1))
        n = len(frame)
        events = int(frame.any_discovery.sum() + frame.failed.sum())
        upper = 1.0 if events == n else beta.ppf(1 - 0.025 / 3, events + 1, n - events)
        assert summary["conservative_upper"] == pytest.approx(upper)
        assert summary["null_gate_passed"] == bool(
            n == 1200 and not frame.failed.any() and upper <= 0.075
        )


@pytest.mark.skipif(
    not (
        (ROOT / "validation/m2-3/milo/verify.py").exists()
        and available_image("arm64")
        and available_image("amd64")
    ),
    reason="requires archived validation verifier and both worker architectures",
)
def test_live_same_and_cross_arch_replay(tmp_path):
    import json
    import sys

    output = tmp_path / "parity.json"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "validation/m2-3/milo/verify.py"),
            "parity",
            "independent",
            available_image("arm64"),
            available_image("amd64"),
            str(output),
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": f"{ROOT / 'src'}:{ROOT}"},
        check=True,
    )
    replay = json.loads(output.read_bytes())
    assert replay["same"]["passed"] and replay["cross"]["passed"]


def test_milode_rejects_locally_unreplicated_neighborhood():
    image = available_image()
    if not image:
        pytest.skip("Pinned M2-3 R runtime unavailable")
    code = """
    source('/drivers/scrna_milode.R')
    meta <- data.frame(sample=1:8, donor=factor(1:8),
                       condition=factor(rep(0:1, each=4)))
    weak <- local_support(meta, c(1:4, 5), 'condition', 1L)
    stopifnot(weak$test_donors == 1L, weak$reason == 'insufficient_local_donors')
    meta$donor <- factor(rep(1:4, times=2))
    paired <- local_support(meta, c(1,2,3,7,8), c('donor','condition'), 1L)
    stopifnot(paired$informative_pairs == 1L,
              paired$reason == 'insufficient_local_pairs')
    stopifnot(is.na(local_support(meta, 1:8, c('donor','condition'), 1L)$reason))
    """
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--entrypoint",
            "Rscript",
            "-v",
            f"{DRIVERS}:/drivers:ro",
            image,
            "--vanilla",
            "-e",
            code,
        ],
        check=True,
    )


def test_reject_single_level_categorical_covariate():
    p = mm.MiloParameters.model_validate(_params(covariates=["batch"]))
    obs = _metadata([(f"d{i}", "a" if i % 2 else "b") for i in range(8)])
    obs["cov_0"] = pd.Categorical(["single batch"] * len(obs))
    with pytest.raises(
        ValueError, match="^Rank-deficient or saturated donor-level design$"
    ):
        mm._prepare_design(obs, p)
