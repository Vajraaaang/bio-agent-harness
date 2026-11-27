"""Multi-chain NumPyro sampling of pertpy's scCODA and tascCODA models."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

import numpy as np

from .scrna_composition import (
    CompositionEffect,
    CompositionResult,
    ReferenceComparison,
    ReferenceSensitivity,
    SamplingDiagnostics,
    TreeNodeEffect,
    _posterior_fdr,
    eligible_alternates,
)
from .scrna_composition_design import design_matrix, tree_axis


def run_pertpy(data, spec, runtime, base) -> CompositionResult:
    fields = base.model_dump() | {"runtime": runtime}
    try:
        if any(version(name) != v for name, v in runtime.packages().items()):
            return CompositionResult(**(fields | {"reason": "scCODA_version_mismatch"}))
        return CompositionResult(**(fields | fit_summary(data, spec)))
    except (PackageNotFoundError, ImportError, OSError):
        return CompositionResult(
            **(fields | {"reason": "scCODA_dependency_unavailable"})
        )
    except (
        ArithmeticError,
        AttributeError,
        LookupError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as error:
        return CompositionResult(
            **(
                fields
                | {
                    "status": "failed",
                    "reason": f"scCODA_fit_failed_{type(error).__name__}",
                }
            )
        )


def _fit(data, spec, reference, seed):
    import jax
    import jax.numpy as jnp
    import pandas as pd
    from anndata import AnnData
    from numpyro.infer import MCMC, NUTS
    from pertpy.tools import Sccoda

    jax.config.update("jax_enable_x64", True)
    groups, columns = design_matrix(
        data, spec.baseline_condition, spec.paired, spec.adjust_batch, spec.covariates
    )
    dataset = AnnData(
        X=np.array([r.counts for r in data.samples], dtype=float),
        obs=pd.DataFrame(
            columns, index=[f"profile_{i}" for i in range(len(data.samples))]
        ),
        var=pd.DataFrame(index=list(data.cell_types)),
    )
    options = {}
    if spec.tree_parents is None:
        model = Sccoda()
    else:
        from ete4 import Tree
        from pertpy.tools import Tasccoda

        root, children = tree_axis(data.cell_types, spec.tree_parents)
        tree = Tree()
        tree.name = root
        pending = [tree]
        while pending:
            node = pending.pop()
            pending.extend(
                node.add_child(name=child)
                for child in sorted(children.get(node.name, ()))
            )
        dataset.uns["lineage"] = tree
        options["tree_key"] = "lineage"
        model = Tasccoda()
    prepared = model.prepare(
        dataset, formula=" + ".join(columns), reference_cell_type=reference, **options
    )
    configuration = prepared.uns["scCODA_params"]
    if list(prepared.var_names) != list(data.cell_types) or list(
        configuration["covariate_names"]
    ) != list(columns):
        raise ValueError("pertpy changed the declared effect axes")
    ref = (
        np.asarray(configuration["reference_index"])
        if spec.tree_parents is not None
        else configuration["reference_index"]
    )
    model.set_init_mcmc_states(
        seed, ref, prepared
    )  # Computes the tree's scaled penalties.

    # Capture the static reference and design before JAX traces NUTS.
    # NumPyro splits the PRNG key and initializes each chain independently.
    def posterior():
        return model.model(
            jnp.asarray(prepared.X),
            jnp.asarray(prepared.obsm["covariate_matrix"]),
            jnp.asarray(prepared.obsm["sample_counts"]),
            ref,
            prepared,
        )

    sampler = MCMC(
        NUTS(
            posterior,
            target_accept_prob=spec.target_accept_probability,
            dense_mass=spec.dense_mass,
        ),
        num_chains=spec.num_chains,
        num_warmup=spec.num_warmup,
        num_samples=spec.num_samples,
        chain_method="sequential",
        progress_bar=False,
    )
    sampler.run(jax.random.PRNGKey(seed), extra_fields=("accept_prob",))
    samples = {
        k: np.asarray(v) for k, v in sampler.get_samples(group_by_chain=True).items()
    }
    monitors = {
        k: samples[k]
        for k in (
            ("alpha", "ind_raw", "b_offset", "sigma_d")
            if spec.tree_parents is None
            else ("alpha", "a_0", "a_1", "b_raw_0", "b_raw_1")
        )
    }
    monitors["beta"] = np.delete(
        samples["beta"], data.cell_types.index(reference), axis=-1
    )
    if spec.tree_parents is not None:
        monitors["b_tilde"] = np.delete(samples["b_tilde"], ref, axis=-1)
    diagnostics = _diagnostics(
        monitors, sampler.get_extra_fields(group_by_chain=True), spec, seed
    )
    return samples, groups, configuration, diagnostics


def _diagnostics(monitors, fields, spec, seed):
    from arviz_stats.base import array_stats

    diverging = np.asarray(fields["diverging"])
    acceptance = np.asarray(fields["accept_prob"])
    shape = (spec.num_chains, spec.num_samples)
    if (
        diverging.shape != shape
        or diverging.dtype.kind != "b"
        or acceptance.shape != shape
    ):
        raise ValueError("Invalid chain or draw axis")
    if not np.isfinite(acceptance).all() or np.any((acceptance < 0) | (acceptance > 1)):
        raise ValueError("Invalid acceptance probability")
    parameter_draws = []
    for draws in monitors.values():
        if draws.shape[:2] != shape:
            raise ValueError("Posterior chain axis mismatch")
        parameter_draws.append(draws.reshape(*shape, -1))
    values = np.concatenate(parameter_draws, axis=2)
    stats = []
    for func, method, reduce in (
        (array_stats.rhat, "rank", np.max),
        (array_stats.ess, "bulk", np.min),
        (array_stats.ess, "tail", np.min),
    ):
        metrics = func(
            values,
            chain_axis=0,
            draw_axis=1,
            method=method,
            **({"prob": 0.05} if method == "tail" else {}),
        )
        stats.append(float(reduce(metrics)) if np.isfinite(metrics).all() else None)
    rhat, bulk, tail = stats
    passed = (
        not diverging.any()
        and acceptance.mean() > 0
        and rhat is not None
        and 0 < rhat <= 1.01
        and bulk is not None
        and bulk >= 400
        and tail is not None
        and tail >= 400
    )
    return SamplingDiagnostics(
        chains=shape[0],
        draws=shape[1],
        warmup=spec.num_warmup,
        seed=seed,
        divergent_transitions=int(diverging.sum()),
        mean_acceptance_probability=float(acceptance.mean()),
        max_r_hat=rhat,
        min_ess_bulk=bulk,
        min_ess_tail=tail,
        monitored_parameters=values.shape[2],
        between_chain_convergence="passed" if passed else "failed",
    )


def _interval(draws, level):
    tail = (1 - level) / 2
    lower, median, upper = map(float, np.quantile(draws, (tail, 0.5, 1 - tail)))
    return median, (lower, upper)


def _effect_rows(data, spec, samples, groups, config):
    betas = samples["beta"][:, :, : len(groups)]
    node_rows = []
    if spec.tree_parents is None:
        # pertpy defines inclusion by |beta| > 0.001. Apply the posterior FDR cutoff
        # to the prespecified condition contrasts, excluding nuisance coefficients.
        included = np.abs(betas) > 1e-3
        pips = included.mean(axis=(0, 1))
        candidates = [
            c
            for c in np.unique(pips)
            if c > 0 and np.mean(1 - pips[pips >= c]) <= spec.target_est_fdr
        ]
        threshold = min(candidates, default=np.inf)
        coeff = np.divide(
            np.where(included, betas, 0).sum(axis=(0, 1)),
            included.sum(axis=(0, 1)),
            out=np.zeros_like(pips),
            where=included.any(axis=(0, 1)),
        )
        coefficients = np.where(pips >= threshold, coeff, 0)
    else:
        # tascCODA selects node medians via its spike-and-slab LASSO threshold.
        pen = config["sslasso_pen_args"]
        l0, l1, theta = pen["lambda_0"], pen["lambda_1_scaled"], pen["theta"]
        delta = np.log((1 - theta) * l0 / (theta * l1)) / (l0 - l1)
        refs = np.sort(config["reference_index"])
        thresholds = np.insert(delta, refs - np.arange(len(refs)), 0)
        nodes = samples["b_tilde"][:, :, : len(groups)]
        medians = np.median(nodes, axis=(0, 1))
        coefficients = (
            np.where(np.abs(medians) > thresholds, medians, 0)
            @ config["ancestor_matrix"].T
        )
        for i, group in enumerate(groups):
            for j, node in enumerate(config["node_names"]):
                median, interval = _interval(
                    nodes[:, :, i, j], spec.credible_interval_level
                )
                node_rows.append(
                    TreeNodeEffect(
                        condition=group,
                        node=node,
                        posterior_median=median,
                        ci_low=interval[0],
                        ci_high=interval[1],
                        credible_interval_level=spec.credible_interval_level,
                        reference_constrained=j in refs,
                    )
                )
    rows = []
    for i, group in enumerate(groups):
        for j, cell in enumerate(data.cell_types):
            if cell == spec.reference_cell_type:
                continue
            median, interval = _interval(
                betas[:, :, i, j], spec.credible_interval_level
            )
            value = float(coefficients[i, j])
            rows.append(
                CompositionEffect(
                    condition=group,
                    cell_type=cell,
                    posterior_median=median,
                    ci_low=interval[0],
                    ci_high=interval[1],
                    credible_interval_level=spec.credible_interval_level,
                    relative_log_coefficient=value or None,
                    credible_effect=value != 0,
                    posterior_inclusion_probability=(
                        float(pips[i, j]) if spec.tree_parents is None else None
                    ),
                )
            )
    return tuple(rows), tuple(node_rows)


def fit_summary(data, spec):
    primary, groups, config, diagnostics = _fit(
        data, spec, spec.reference_cell_type, spec.seed
    )
    result = {
        "sampling": diagnostics,
        "zero_replacement": 0.5 if any(0 in r.counts for r in data.samples) else None,
    }
    if diagnostics.between_chain_convergence != "passed":
        return result | {
            "status": "failed",
            "reason": "primary_sampling_diagnostics_failed",
        }
    alt_reference = eligible_alternates(data, spec)[0]
    alt_seed = int(np.random.SeedSequence([spec.seed, 1]).generate_state(1)[0])
    alternate, _, _, alt_diagnostics = _fit(data, spec, alt_reference, alt_seed)
    comparisons = []
    if alt_diagnostics.between_chain_convergence == "passed":
        ref = data.cell_types.index(alt_reference)
        for i, group in enumerate(groups):
            for j, cell in enumerate(data.cell_types):
                if j == ref:
                    continue
                median, interval = _interval(
                    primary["beta"][:, :, i, j] - primary["beta"][:, :, i, ref],
                    spec.credible_interval_level,
                )
                alt_median, alt_interval = _interval(
                    alternate["beta"][:, :, i, j], spec.credible_interval_level
                )
                comparisons.append(
                    ReferenceComparison(
                        condition=group,
                        cell_type=cell,
                        primary_rebased_median=median,
                        alternate_median=alt_median,
                        credible_interval_level=spec.credible_interval_level,
                        primary_rebased_interval=interval,
                        alternate_interval=alt_interval,
                    )
                )
    result["reference_sensitivity"] = ReferenceSensitivity(
        reference_cell_type=alt_reference,
        sampling=alt_diagnostics,
        comparisons=tuple(comparisons),
    )
    if not comparisons:
        return result | {
            "status": "failed",
            "reason": "alternate_sampling_diagnostics_failed",
        }
    rows, nodes = _effect_rows(data, spec, primary, groups, config)
    return result | {
        "status": "succeeded",
        "reason": None,
        "effects": rows,
        "node_effects": nodes,
        "est_fdr": _posterior_fdr(rows),
    }
