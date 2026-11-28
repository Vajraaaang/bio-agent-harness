"""Mounted perturbation methods on matched expression and guide UMI measurements."""

import subprocess
import tempfile
from importlib.metadata import version
from pathlib import Path
from typing import Literal

import h5py
import numpy as np
import pandas as pd
from pydantic import Field
from scipy import sparse
from scipy.io import mmwrite
from scipy.stats import binomtest, chi2, false_discovery_control

from devbench.core._files import read_bounded_file, read_bounded_json
from devbench.core.hdf5_custody import validate_hdf5_tree
from devbench.core.scientific_types import FrozenContract, Identifier
from rna_kernels.m2_contract import write_wave4_outputs


class ScreenParameters(FrozenContract):
    donor_key: Identifier = "donor"
    guide_threshold: int = Field(default=5, ge=1, le=1_000)
    seed: int = Field(default=0, ge=0, lt=2**31)


class SceptreParameters(ScreenParameters):
    moi: Literal["low", "high"]
    categorical_covariates: list[Identifier] = Field(default_factory=list, max_length=8)
    numeric_covariates: list[Identifier] = Field(default_factory=list, max_length=8)
    calibration_pairs: int = Field(default=256, ge=64, le=4096)


class GuideMap(FrozenContract):
    guide_ids: tuple[Identifier, ...] = Field(min_length=2, max_length=4096)
    targets: tuple[Identifier, ...] = Field(min_length=2, max_length=4096)
    discovery_pairs: tuple[tuple[Identifier, Identifier], ...] = Field(
        default=(), max_length=4096
    )


PARAMETERS = {
    "scrna_sceptre": SceptreParameters,
    "scrna_mixscape": ScreenParameters,
    "scrna_cinema_ot": ScreenParameters,
}


def _read_screen(paths, params):
    from anndata import AnnData
    from anndata.io import read_elem, sparse_dataset

    mapping = GuideMap.model_validate_json(read_bounded_file(paths["guides"], 4 << 20))
    ids, targets = mapping.guide_ids, mapping.targets
    if (
        len(ids) != len(set(ids))
        or len(ids) != len(targets)
        or "non-targeting" not in targets
    ):
        raise ValueError(
            "Guide IDs must map uniquely and include non-targeting controls"
        )
    with h5py.File(paths["expression"], "r") as h5:
        validate_hdf5_tree(h5)
        node = h5["X"]
        mat = sparse_dataset(node) if isinstance(node, h5py.Group) else node
        n, g = mat.shape
        if n * g > 8_000_000 or n * len(ids) > 2_000_000 or n < 10:
            raise ValueError(
                "Screen exceeds mounted size limits or has insufficient cells"
            )
        x = mat[:]
        obs, var = h5["obs"], h5["var"]
        cells = pd.Index(read_elem(obs[obs.attrs["_index"]]))
        genes = pd.Index(read_elem(var[var.attrs["_index"]]))
        covariates = [
            params.donor_key,
            *getattr(params, "categorical_covariates", ()),
            *getattr(params, "numeric_covariates", ()),
        ]
        if len(set(covariates)) != len(covariates):
            raise ValueError("Duplicate screen covariate")
        metadata = pd.DataFrame({k: read_elem(obs[k]) for k in covariates}, index=cells)
        if metadata.isna().any().any() or any(
            not isinstance(v, str) or not v.strip() for v in metadata[params.donor_key]
        ):
            raise ValueError("Invalid screen covariates or biological units")
        guide_node = h5["obsm/guide_counts"]
        if tuple(guide_node.attrs.get("column-order", ())) != ids:
            raise ValueError("Guide count columns must match the bound guide-ID axis")
        guide_frame = read_elem(guide_node)
        if (
            not cells.equals(guide_frame.index)
            or not cells.is_unique
            or not genes.is_unique
        ):
            raise ValueError("Screen measurement axes do not match")
        guides = guide_frame.to_numpy()
    for v in (x.data if sparse.issparse(x) else x, guides):
        if (
            not np.issubdtype(v.dtype, np.number)
            or not np.isfinite(v).all()
            or (v < 0).any()
            or (v > 2**31 - 1).any()
            or (v != np.floor(v)).any()
        ):
            raise ValueError(
                "Expression and guide assays require finite nonnegative integer UMIs"
            )
    if np.any(np.asarray(x.sum(axis=1)) <= 0):
        raise ValueError("Empty RNA libraries")
    data = AnnData(X=x, obs=metadata, var=pd.DataFrame(index=genes))
    return data, guides, mapping


def _effective_levels(values):
    """Inverse collision probability, in equally weighted distinct levels."""
    if len(values) == 0:
        return 0.0
    _, counts = np.unique(values, return_counts=True)
    return float(len(values) ** 2 / np.square(counts.astype(float)).sum())


def _ntc_qq_support(ps, tested):
    n = len(ps)
    # SCEPTRE 0.99.0 has 499 first-stage resamples. Adjacent fitted p-values
    # closer than its initial probability resolution cannot establish support
    # merely by being distinct floating-point numbers.
    levels = _effective_levels(np.minimum(np.floor(500 * ps), 499))
    guides = _effective_levels([r["guide_target"] for r in tested])
    responses = _effective_levels([r["gene"] for r in tested])
    ordered = np.sort(ps)
    gap = float(np.max(ordered - np.arange(n) / n)) if n else None
    # The one-sided nominal 99% DKW margin is descriptive for dependent pairs.
    # Allow a quarter of the probability scale in additional conservative
    # displacement, so discretely super-uniform CRTs need not be exactly uniform.
    limit = 0.25 + np.sqrt(np.log(100) / (2 * n)) if n else None
    spread = float(np.quantile(ps, 0.9) - np.quantile(ps, 0.1)) if n else None
    if n == 0 or guides < 2 or responses < 4:
        shape = "insufficient_effective_control_support"
    elif levels < 4 or spread < 0.25:
        shape = "uninformative_p_value_dispersion"
    elif gap > limit:
        shape = "strongly_conservative_qq_shift"
    else:
        shape = "informative"
    return dict(
        ntc_qq_support=shape,
        ntc_effective_p_levels=levels,
        ntc_effective_guides=guides,
        ntc_effective_responses=responses,
        ntc_central_80pct_span=spread,
        ntc_conservative_cdf_gap=gap,
        ntc_conservative_cdf_limit=float(limit) if n else None,
    )


def ntc_diagnostics(rows):
    """Evaluate frozen screen-specific null diagnostics independently of discovery."""
    controls = [r for r in rows if r["role"] == "ntc"]
    identities = {(r["guide_target"], r["gene"]) for r in controls}
    if len(identities) != len(controls):
        raise ValueError("Duplicated SCEPTRE calibration pair")
    tested = [r for r in controls if r["p_value"] is not None]
    ps = np.array([r["p_value"] for r in tested], dtype=float)
    if np.any(~np.isfinite(ps) | (ps < 0) | (ps > 1)):
        raise ValueError("Invalid calibration probability")
    n = len(ps)
    hits = int(np.count_nonzero(ps <= 0.05))
    rate = hits / n if n else None
    # Pairs share guides, responses and cells. This nominal binomial screen is
    # an inflation diagnostic, not a confidence bound across independent screens.
    nominal = binomtest(hits, n, p=0.05, alternative="greater") if n else None
    n_guides = len({r["guide_target"] for r in tested})
    n_responses = len({r["gene"] for r in tested})
    inflation = (
        float(np.median(chi2.isf(np.maximum(ps, 1e-300), 1)) / chi2.ppf(0.5, 1))
        if n
        else None
    )
    # QQ landmarks retain expected and observed quantiles on the raw p scale.
    quantiles = [0.01, 0.05, 0.1, 0.25, 0.5, 0.75, 0.9]
    qq = [[q, float(np.quantile(ps, q))] for q in quantiles] if n else []
    support = _ntc_qq_support(ps, tested)
    if n < 64 or n_guides < 4 or n_responses < 8:
        status = "insufficient_ntc_pairs"
    elif nominal.pvalue < 0.05:
        status = "miscalibrated_inflated"
    elif support["ntc_qq_support"] != "informative":
        status = "insufficient_ntc_pairs"
    elif inflation > 1.5:
        status = "miscalibrated_inflated"
    else:
        status = "calibrated"
    return dict(
        **support,
        ntc_calibration_status=status,
        n_ntc_pairs=n,
        n_ntc_failures=len(controls) - n,
        ntc_rejections=hits,
        n_ntc_guides=n_guides,
        n_ntc_responses=n_responses,
        ntc_rejection_rate=rate,
        ntc_lambda=inflation,
        ntc_qq=qq,
        ntc_alpha=0.05,
        ntc_binomial_reference_p=float(nominal.pvalue) if nominal else None,
        ntc_binomial_reference_lower95=float(nominal.proportion_ci().low)
        if nominal
        else None,
        ntc_dependence="Pairs share cells, guides and responses in one screen.",
        ntc_unit="guide_response_pair",
        ntc_lambda_ceiling=1.5,
    )


def _adjust(rows):
    for role in ("ntc", "discovery"):
        family = [r for r in rows if r["role"] == role]
        if family:
            ps = np.array(
                [1.0 if r["p_value"] is None else r["p_value"] for r in family]
            )
            for row, q in zip(family, false_discovery_control(ps), strict=True):
                row["q_value"] = float(q) if row["p_value"] is not None else None


def _sceptre(data, guides, mapping, params, purpose, scratch):
    pairs = mapping.discovery_pairs
    if (
        not pairs
        or len(set(pairs)) != len(pairs)
        or any(
            t == "non-targeting" or t not in mapping.targets or g not in data.var_names
            for t, g in pairs
        )
    ):
        raise ValueError("Distinct measured targeting discovery pairs are required")
    mmwrite(scratch / "expression.mtx", sparse.coo_matrix(data.X.T))
    mmwrite(scratch / "guides.mtx", sparse.coo_matrix(guides.T))
    pd.DataFrame({"gene": data.var_names}).to_csv(scratch / "genes.csv", index=False)
    pd.DataFrame({"grna_id": mapping.guide_ids, "grna_target": mapping.targets}).to_csv(
        scratch / "guides.csv", index=False
    )
    pd.DataFrame(pairs, columns=["grna_target", "response_id"]).to_csv(
        scratch / "pairs.csv", index=False
    )
    meta = _design(data, params)
    meta.to_csv(scratch / "covariates.csv", index=False)
    (scratch / "parameters.json").write_text(params.model_dump_json())
    subprocess.run(
        [
            "Rscript",
            "--vanilla",
            str(Path(__file__).with_name("r") / "scrna_sceptre.R"),
            str(scratch),
        ],
        check=True,
        timeout=7200,
    )
    fit = pd.read_csv(
        scratch / "fit.csv",
        dtype={"guide_target": str, "gene": str},
        keep_default_na=False,
    )
    rows = []
    for r in fit.itertuples():
        p = float(r.p_value) if r.p_value != "" else None
        effect = float(r.effect) if r.effect != "" else None
        if (
            not r.pass_qc
            or p is None
            or effect is None
            or not np.isfinite(effect)
            or not np.isfinite(p)
        ):
            p = effect = None
        if p is not None and not 0 <= p <= 1:
            raise ValueError("SCEPTRE returned invalid probability")
        rows.append(
            dict(
                role=r.role,
                guide_target=r.guide_target,
                gene=r.gene,
                effect=effect,
                p_value=p,
                estimate_status="estimated" if p is not None else "failed",
                n_nonzero_treated=int(r.n_nonzero_treated),
                n_nonzero_control=int(r.n_nonzero_control),
            )
        )
    if {
        (r["guide_target"], r["gene"]) for r in rows if r["role"] == "discovery"
    } != set(pairs):
        raise ValueError("Incomplete SCEPTRE discovery family")
    if any(
        r["role"] == "ntc"
        and r["guide_target"]
        not in {
            i
            for i, t in zip(mapping.guide_ids, mapping.targets, strict=True)
            if t == "non-targeting"
        }
        for r in rows
    ):
        raise ValueError("Calibration results must use bound NTC guides")
    _adjust(rows)
    diagnostics = ntc_diagnostics(rows)
    calibrated = diagnostics["ntc_calibration_status"] == "calibrated"
    return dict(
        rows=rows,
        method="sceptre",
        resampling_mechanism="crt",
        **diagnostics,
        assignment=read_bounded_json(scratch / "assignment.json", 65536),
        epistemic_purpose=purpose if calibrated else "exploratory",
        e5_promoted=False,
        control_group="nt_cells" if params.moi == "low" else "complement",
        design_covariates=list(meta.columns[1:]),
        library_covariate="log(response_n_umis)",
    )


def _pertpy(operation, data, guides, mapping, params):
    import scanpy as sc
    from pertpy import tools as pt

    calls = guides >= params.guide_threshold
    keep = calls.sum(axis=1) == 1
    data = data[keep].copy()
    if not data.n_obs or data.n_obs > 8000:
        raise ValueError(
            "Single-assignment perturbation cells required within matching budget"
        )
    labels = np.asarray(mapping.targets)[np.argmax(calls[keep], axis=1)]
    data.obs["perturbation"] = labels
    treated = sorted(set(labels) - {"non-targeting"})
    if not treated or "non-targeting" not in labels:
        raise ValueError("Matched control and targeted populations required")
    sc.pp.normalize_total(data, target_sum=1e4)
    sc.pp.log1p(data)
    n_pcs = min(15, data.n_obs - 1, data.n_vars - 1)
    sc.pp.pca(data, n_comps=n_pcs, random_state=params.seed)
    rows = []
    donor_key = params.donor_key
    if operation == "scrna_mixscape":
        model = pt.Mixscape()
        counts = data.obs.groupby(donor_key, observed=True)["perturbation"].apply(
            lambda x: (x == "non-targeting").sum()
        )
        if counts.min() < 5:
            raise ValueError("At least five NTC cells required in each donor")
        model.perturbation_signature(
            data,
            "perturbation",
            "non-targeting",
            split_by=donor_key,
            n_neighbors=min(20, int(counts.min())),
            use_rep="X_pca",
        )
        model.mixscape(
            data,
            "perturbation",
            "non-targeting",
            layer="X_pert",
            split_by=donor_key,
            random_state=params.seed,
        )
        group = data.obs.groupby(
            [donor_key, "perturbation", "mixscape_class_global"], observed=True
        ).size()
        rows = [
            dict(donor=str(d), target=str(t), classification=str(c), count=int(v))
            for (d, t, c), v in group.items()
        ]
    else:
        model = pt.Cinemaot()
        for donor, sub in data.obs.groupby(donor_key, observed=True):
            for label in sorted(set(sub.perturbation) - {"non-targeting"}):
                use = sub[sub.perturbation.isin(["non-targeting", label])]
                nt = (use.perturbation == "non-targeting").sum()
                if min(nt, len(use) - nt) < 5 or nt * (len(use) - nt) > 2_000_000:
                    raise ValueError(
                        "Insufficient or oversized within-donor matching panel"
                    )
                ad = data[use.index].copy()
                de = model.causaleffect(
                    ad,
                    pert_key="perturbation",
                    control="non-targeting",
                    dim=min(n_pcs, len(use) - 1),
                    random_state=params.seed,
                )
                estimates = np.asarray(de.X.mean(axis=0)).ravel()
                rows.extend(
                    dict(donor=str(donor), target=label, gene=str(g), effect=float(v))
                    for g, v in zip(ad.var_names, estimates, strict=True)
                )
    return dict(
        rows=rows,
        method="pertpy.Mixscape"
        if operation == "scrna_mixscape"
        else "pertpy.Cinemaot",
        package_version=version("pertpy"),
        epistemic_purpose="exploratory",
        e5_promoted=False,
        n_single_assignment=int(keep.sum()),
        n_excluded=int((~keep).sum()),
    )


def run_m2(operation, paths, params, outputs, *, epistemic_purpose):
    if set(paths) != {"expression", "guides"}:
        raise ValueError("Expected matched expression and guide metadata")
    p = PARAMETERS[operation].model_validate(params)
    data, guides, mapping = _read_screen(paths, p)
    if operation == "scrna_sceptre":
        with tempfile.TemporaryDirectory() as tmp:
            result = _sceptre(data, guides, mapping, p, epistemic_purpose, Path(tmp))
        columns = ["role", "guide_target", "gene", "effect", "p_value", "q_value"]
    else:
        if epistemic_purpose == "confirmatory":
            raise ValueError(
                "Counterfactual matching and efficacy classification are exploratory"
            )
        result = _pertpy(operation, data, guides, mapping, p)
        columns = list(result["rows"][0])
    result.update(
        status="completed",
        sample_count=data.n_obs,
        donor_count=data.obs[p.donor_key].nunique(),
    )
    side = dict(
        columns=columns,
        rows=[[r[c] for c in columns] for r in result["rows"][:4096]],
        axis_labels={"x": "Perturbation", "y": "Fitted measure"},
        transformations=[
            "Within-donor classification or matching"
            if operation != "scrna_sceptre"
            else "SCEPTRE conditional randomization"
        ],
        sample_count=data.n_obs,
        donor_count=result["donor_count"],
    )
    return write_wave4_outputs(
        operation, paths, p.model_dump(mode="json"), outputs, result, side
    )


def _design(data, params):
    meta = pd.DataFrame({"cell": data.obs_names})
    for i, k in enumerate((params.donor_key, *params.categorical_covariates)):
        codes = pd.factorize(data.obs[k], sort=True)[0]
        if len(np.unique(codes)) < 2:
            if k != params.donor_key:
                raise ValueError("Constant declared covariate")
            continue
        meta[f"cat{i}"] = codes
    for i, k in enumerate(params.numeric_covariates):
        vals = pd.to_numeric(data.obs[k], errors="raise").to_numpy()
        if not np.isfinite(vals).all():
            raise ValueError("Nonfinite technical covariate")
        meta[f"num{i}"] = vals
    return meta


def _verify_pairs(rows, mapping):
    ntcs = {
        g
        for g, t in zip(mapping.guide_ids, mapping.targets, strict=True)
        if t == "non-targeting"
    }
    discovery = [
        (r["guide_target"], r["gene"]) for r in rows if r["role"] == "discovery"
    ]
    if (
        set(discovery) != set(mapping.discovery_pairs)
        or len(discovery) != len(mapping.discovery_pairs)
        or any(r["guide_target"] not in ntcs for r in rows if r["role"] == "ntc")
    ):
        raise ValueError("SCEPTRE result family differs from the sealed guide design")


def verify_sceptre_result(result, parameters, epistemic_purpose, *, guides_path=None):
    """Independently recompute family BH and diagnostics from retained CRT outputs."""
    params = SceptreParameters.model_validate(parameters)
    rows = result["rows"]
    for row in rows:
        p, q, effect = row["p_value"], row["q_value"], row["effect"]
        if row["role"] not in {"discovery", "ntc"}:
            raise ValueError("Unknown SCEPTRE family")
        if row["estimate_status"] == "failed":
            if (p, q, effect) != (None, None, None):
                raise ValueError("Failed estimate must have missing p/q/effect")
        elif (
            row["estimate_status"] != "estimated"
            or type(p) not in (int, float)
            or type(q) not in (int, float)
            or type(effect) not in (int, float)
            or not 0 <= p <= q <= 1
            or not np.isfinite(effect)
        ):
            raise ValueError("Invalid SCEPTRE estimate")
    if guides_path is not None:
        _verify_pairs(
            rows,
            GuideMap.model_validate_json(read_bounded_file(Path(guides_path), 4 << 20)),
        )
    expected = [dict(row) for row in rows]
    _adjust(expected)
    diagnostics = ntc_diagnostics(rows)
    calibrated = diagnostics["ntc_calibration_status"] == "calibrated"
    fields = dict(
        method="sceptre",
        resampling_mechanism="crt",
        calibration_status="uncalibrated_L1",
        claim_tier="L1_execution_verified",
        e5_promoted=False,
        clinical_release_allowed=False,
        control_group="nt_cells" if params.moi == "low" else "complement",
        epistemic_purpose=epistemic_purpose if calibrated else "exploratory",
        parameters=params.model_dump(mode="json"),
    )
    _verify_ntc_diagnostics(result, diagnostics)
    if (
        expected != rows
        or not any(row["role"] == "discovery" for row in rows)
        or any(result.get(k) != v for k, v in fields.items())
        or len([r for r in rows if r["role"] == "ntc"]) > params.calibration_pairs
    ):
        raise ValueError(
            "SCEPTRE calibration, family adjustment or provenance mismatch"
        )
    n, m, u = (
        result["assignment"][k]
        for k in ("n_qc_cells", "n_assigned", "n_multi_assigned")
    )
    if (
        not 0 <= u <= m <= n <= result["sample_count"]
        or (params.moi == "low" and u)
        or result["assignment"]["package_version"] != "0.99.0"
    ):
        raise ValueError("Invalid guide assignment diagnostics")


def _verify_ntc_diagnostics(result, diagnostics):
    for key, value in diagnostics.items():
        actual = result.get(key)
        if isinstance(value, (float, list)):
            left = np.asarray(actual)
            right = np.asarray(value)
            # SciPy inverts the binomial CDF with a root finder (xtol 2e-12).
            atol = 2e-12 if key == "ntc_binomial_reference_lower95" else 1e-15
            if (
                left.shape != right.shape
                or left.dtype.kind not in "iuf"
                or not np.allclose(left, right, rtol=1e-12, atol=atol)
            ):
                raise ValueError("SCEPTRE numerical calibration mismatch")
        elif actual != value:
            raise ValueError("SCEPTRE empirical calibration mismatch")
