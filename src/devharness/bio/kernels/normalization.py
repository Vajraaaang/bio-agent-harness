"""PyDESeq2 audited dispersion calibration (parametric default + MAP-preserving retry)."""

from __future__ import annotations

import importlib.metadata
import warnings
from typing import Any, Literal

import numpy as np
import pandas as pd
from scipy.optimize import minimize_scalar

from devharness.bio.kernels.streaming_rle import streaming_median_ratio_factors


def retry_dispersion(
    counts: np.ndarray,
    design_matrix: np.ndarray,
    mu: np.ndarray,
    alpha_hat: float,
    min_disp: float,
    max_disp: float,
    prior_disp_var: float | None,
    cr_reg: bool,
    prior_reg: bool,
) -> tuple[float, dict[str, Any]] | None:
    """Grid-validated bounded scalar fallback preserving MAP prior penalty when PyDESeq2 fails."""
    from pydeseq2.utils import nb_nll

    def objective(log_alpha: float) -> float:
        alpha = float(np.exp(log_alpha))
        loss = float(nb_nll(counts, mu, alpha))
        if cr_reg:
            w = mu / (1.0 + mu * alpha)
            gram = (design_matrix.T * w) @ design_matrix
            sign, log_det = np.linalg.slogdet(gram)
            if sign <= 0 or not np.isfinite(log_det):
                return float("inf")
            loss += 0.5 * float(log_det)
        if prior_reg and prior_disp_var is not None:
            loss += float((log_alpha - np.log(alpha_hat)) ** 2 / (2.0 * prior_disp_var))
        return loss

    grid = np.linspace(np.log(min_disp), np.log(max_disp), 129)
    scores = np.array([objective(float(v)) for v in grid], dtype=float)
    if not np.isfinite(scores).all():
        return None
    best = int(np.argmin(scores))
    fit = minimize_scalar(
        objective,
        bounds=(float(grid[max(0, best - 1)]), float(grid[min(128, best + 1)])),
        method="bounded",
        options={"xatol": 1e-9, "maxiter": 500},
    )
    if not fit.success or not np.isfinite(fit.fun):
        return None
    score, log_alpha = min((float(fit.fun), float(fit.x)), (float(scores[best]), float(grid[best])))
    if score > float(scores[best]) + 1e-8:
        return None
    return float(np.exp(log_alpha)), {
        "method": "bounded_scalar_with_grid_validation",
        "grid_points": 129,
        "objective": score,
        "prior_penalty_included": bool(prior_reg),
    }


def calibrate_dispersions(
    counts: np.ndarray,
    gene_ids: list[str],
    metadata: pd.DataFrame,
    design_df: pd.DataFrame,
    *,
    fit_type: str = "parametric",
    strict: bool = False,
    size_factors: np.ndarray | None = None,
) -> dict[str, Any]:
    """Fit PyDESeq2 parametric-default dispersions with disclosed mean fallback & retry audit."""
    from pydeseq2.dds import DeseqDataSet
    from pydeseq2.default_inference import DefaultInference

    arr = np.asarray(counts, dtype=np.int64)
    if size_factors is not None:
        factors = np.asarray(size_factors, dtype=float)
        if (
            factors.shape != (arr.shape[1],)
            or not np.all(np.isfinite(factors))
            or np.any(factors <= 0.0)
        ):
            raise ValueError("Supplied size_factors must be finite, positive, and sample-aligned")
        norm_meta: dict[str, Any] = {"method": "precomputed_control_factors"}
    else:
        factors, norm_meta = streaming_median_ratio_factors(
            lambda: [arr.astype(float)], arr.shape[1]
        )
    nonzero = np.any(arr > 0, axis=1)
    nonzero_names = [g for g, ok in zip(gene_ids, nonzero, strict=True) if ok]
    retries: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    mean_converged = dict.fromkeys(nonzero_names, True)

    class AuditedInference(DefaultInference):  # type: ignore[misc]
        def irls(self, *args: Any, **kwargs: Any) -> Any:
            beta, mu, leverage, converged = super().irls(*args, **kwargs)
            failed = [
                nonzero_names[i] for i in np.flatnonzero(~converged) if i < len(nonzero_names)
            ]
            for g in failed:
                mean_converged[g] = False
            if failed:
                diagnostics.append({"code": "dispersion_mean_nonconvergence", "gene_ids": failed})
                if strict:
                    raise ValueError(f"dispersion_mean_nonconvergence: {failed}")
            return beta, mu, leverage, converged

        def alpha_mle(
            self,
            counts: np.ndarray,
            design_matrix: np.ndarray,
            mu: np.ndarray,
            alpha_hat: np.ndarray,
            min_disp: float,
            max_disp: float,
            prior_disp_var: float | None = None,
            cr_reg: bool = True,
            prior_reg: bool = False,
            optimizer: Literal["BFGS", "L-BFGS-B"] = "L-BFGS-B",
        ) -> Any:
            est, conv = super().alpha_mle(
                counts,
                design_matrix,
                mu,
                alpha_hat,
                min_disp,
                max_disp,
                prior_disp_var,
                cr_reg,
                prior_reg,
                optimizer,
            )
            for i in np.flatnonzero(~conv):
                rec = retry_dispersion(
                    counts[:, i],
                    design_matrix,
                    mu[:, i],
                    float(alpha_hat[i]),
                    min_disp,
                    max_disp,
                    prior_disp_var,
                    cr_reg,
                    prior_reg,
                )
                if rec is not None:
                    est[i], info = rec
                    conv[i] = True
                    gid = nonzero_names[i] if i < len(nonzero_names) else f"g{i}"
                    retries.append(
                        {
                            "gene_id": gid,
                            "phase": "map" if prior_reg else "genewise",
                            **info,
                        }
                    )
                else:
                    gid = nonzero_names[i] if i < len(nonzero_names) else f"g{i}"
                    diagnostics.append(
                        {
                            "code": "dispersion_mle_nonconvergence",
                            "phase": "map" if prior_reg else "genewise",
                            "gene_id": gid,
                        }
                    )
                    if strict:
                        raise ValueError(f"dispersion_mle_nonconvergence: {gid}")
            return est, conv

    obs_idx = pd.Index([str(x) for x in metadata.index])
    meta_aligned = metadata.copy()
    meta_aligned.index = obs_idx
    design_aligned = design_df.copy()
    design_aligned.index = obs_idx
    adata_df = pd.DataFrame(arr.T, index=obs_idx, columns=gene_ids)
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        dds = DeseqDataSet(
            counts=adata_df,
            metadata=meta_aligned,
            design=design_aligned,
            inference=AuditedInference(n_cpus=1),
            fit_type=fit_type,
            refit_cooks=False,
            quiet=True,
        )
        dds.obs["size_factors"] = factors
        normed = arr.T / factors[:, None]
        dds.layers["normed_counts"] = normed
        dds.var["_normed_means"] = normed.mean(axis=0)
        dds.fit_genewise_dispersions()
        dds.fit_dispersion_trend()
        dds.fit_dispersion_prior()
        dds.fit_MAP_dispersions()

    trend_type = str(dds.uns.get("disp_function_type", fit_type))
    raw_disp = dds.var["dispersions"]
    nan_genes = [str(g) for g in raw_disp.index[raw_disp.isna()]]
    if nan_genes:
        diagnostics.append({"code": "dispersion_nan_imputed", "gene_ids": nan_genes})
        if strict:
            raise ValueError(f"dispersion_nan_imputed: {nan_genes}")
    dispersions = np.asarray(raw_disp.fillna(0.1), dtype=float)
    return {
        "package": "pydeseq2",
        "version": importlib.metadata.version("pydeseq2"),
        "requested_fit_type": fit_type,
        "trend_type": trend_type,
        "size_factors": factors,
        "normalization": norm_meta,
        "dispersions": np.clip(dispersions, 1e-8, 10.0),
        "mean_converged": mean_converged,
        "optimizer_retries": retries,
        "diagnostics": diagnostics,
        "warnings": list(dict.fromkeys(str(w.message) for w in recorded)),
    }
