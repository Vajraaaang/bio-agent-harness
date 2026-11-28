"""Recover probe measurements from pinned assays and accepted solver outputs."""

from collections import defaultdict
from contextlib import contextmanager

import h5py
import numpy as np

from devbench.core.expression_io import BackedExpression
from devbench.engine.benchmark_protocol import executable_digest
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.plugin_jobs import digest

from .intake import verify_artifact_file
from .receipts import verified_receipt
from .review_evidence import design_evidence, frozen, primary_table


@contextmanager
def assay_source(ctx, db, plan, port="expression"):
    binding = plan["input_bindings"].get(port)
    if not binding:
        raise OperationBlocked("probe_assay_source_required")
    record = ctx.artifact(
        plan["session_id"], binding["artifact_id"], binding["sha256"], db
    )
    if record["ref"]["format"] != "h5ad":
        raise OperationBlocked("probe_assay_source_required")
    with (
        verify_artifact_file(ctx, record, allow_private=ctx.offline_only) as stream,
        h5py.File(stream, "r") as h,
    ):
        yield BackedExpression(h, None)


def _membership(source, design):
    unit, arm = design["biological_unit"], design["contrast"]["factor"]
    labels = source.obs[[unit, arm]]
    if labels.isna().any().any() or not source.obs.index.is_unique:
        raise ValueError("Incomplete or ambiguous donor assignment")
    return list(labels.astype(str).itertuples(index=False, name=None))


def retention(ctx, db, plan):
    column = plan.get("probe_policy", {}).get("retention_column")
    with assay_source(ctx, db, plan) as source:
        if (
            not column
            or column not in source.obs
            or source.obs[column].dtype.kind != "b"
        ):
            raise OperationBlocked("verified_qc_mask_required")
        labels = _membership(source, plan["review_design"])
        counts = defaultdict(lambda: [0, 0])
        for label, keep in zip(labels, source.obs[column], strict=True):
            counts[label][0] += int(keep)
            counts[label][1] += 1
        return [
            {"unit_id": u, "arm": a, "retained": keep, "total": n}
            for (u, a), (keep, n) in counts.items()
        ]


def _cell_fractions(source, labels, effective, fraction_column):
    fractions = None
    if fraction_column:
        if (
            fraction_column not in source.obs
            or source.obs[fraction_column].dtype.kind != "b"
        ):
            raise OperationBlocked("verified_cell_fraction_required")
        fractions = defaultdict(list)
        for key, flag, keep in zip(
            labels, source.obs[fraction_column], effective, strict=True
        ):
            if keep:
                fractions[key].append(int(flag))
    return fractions


def _aggregates(source, plan, features, fraction_column=None):
    from .review_evidence import native_profile_mask

    design = plan["review_design"]
    effective = native_profile_mask(source, plan)
    if effective is None:
        effective = np.ones(source.shape[0], dtype=bool)
    labels = _membership(source, design)
    members = sorted(
        {label for label, keep in zip(labels, effective, strict=True) if keep}
    )
    positions = source.var.index.get_indexer(features)
    if (positions < 0).any() or len(members) * len(features) > 2_000_000:
        raise OperationBlocked("probe_feature_scope_unverified")
    group = {k: i for i, k in enumerate(members)}
    totals = np.zeros(len(group))
    values = np.zeros((len(group), len(features)))
    offset = 0
    for block in source.iter_rows(block_rows=128, max_bytes=16 << 20):
        valid = effective[offset : offset + block.n_obs]
        groups = [
            group[k]
            for k, keep in zip(
                labels[offset : offset + block.n_obs], valid, strict=True
            )
            if keep
        ]
        selected = block.X[valid][:, positions]
        np.add.at(
            values,
            groups,
            selected.toarray() if hasattr(selected, "toarray") else selected,
        )
        np.add.at(totals, groups, np.asarray(block.X[valid].sum(axis=1)).ravel())
        offset += block.n_obs
    if np.any(totals <= 0):
        raise OperationBlocked("unverified_biological_units")
    values = np.log2(1 + 1e6 * values / totals[:, None])
    observations = []
    fractions = _cell_fractions(source, labels, effective, fraction_column)
    for i, (u, a) in enumerate(members):
        r = {
            "unit_id": u,
            "arm": a,
            "library_size": float(totals[i]),
            "expression": dict(zip(features, values[i].tolist(), strict=True)),
        }
        if fractions is not None:
            r["cell_fraction"] = float(np.mean(fractions[(u, a)]))
        observations.append(r)
    return observations


def _control_data(ctx, db, primary, spec, full):
    col = spec.get("control_column")
    with assay_source(ctx, db, primary) as source:
        if not col or col not in source.var or source.var[col].dtype.kind != "b":
            raise OperationBlocked("frozen_control_family_required")
        ids = source.var.index[source.var[col]].astype(str).tolist()
    if not ids:
        raise OperationBlocked("frozen_control_family_required")
    by_id = {r["feature_id"]: r["p_value"] for r in full}
    family = [{"control_id": i, "test_id": i} for i in ids]
    return {
        "null_source": "negative_control",
        "control_family": family,
        "control_results": [
            {**r, "p_value": by_id[r["test_id"]]}
            for r in family
            if r["test_id"] in by_id
        ],
    }


def _actual_refit(ctx, db, primary, fit, ref, sha, params):
    if not isinstance(ref, dict) or set(ref) != {"run_id", "receipt_sha256"}:
        raise ValueError(
            "Diagnostic variants require verified run and receipt references"
        )
    sid = primary["session_id"]
    receipt = verified_receipt(ctx, sid, ref["run_id"], db, local_offline=True)
    p = frozen(db, sid, receipt["plan_id"], primary["aim_id"], primary["aim_version"])
    if (
        digest(receipt) != ref["receipt_sha256"]
        or p["epistemic_purpose"] != "sensitivity_probe"
        or p["execution_lane"] != "tier1_curated"
        or p.get("probe_fit_sha256") != digest(fit)
        or executable_digest(p) != sha
        or (p.get("kernel") or {}).get("parameters") != params
    ):
        raise OperationBlocked("probe_refit_not_current")
    _, rows = primary_table(ctx, db, receipt)
    return p, [{**row, "feature_id": row["hypothesis_id"]} for row in rows]


def _lodo(ctx, db, primary, fit, full, units, payload):
    from devbench.analysis.falsification_probes import assemble_lodo_refits

    roster = {u["unit_id"] for u in units}
    if all("donor_refits" in r for r in full):
        # Produced by the frozen primary solver inside each actual donor refit.
        by_unit = defaultdict(list)
        for row in full:
            for result in row["donor_refits"]:
                by_unit[result["omitted_unit"]].append(
                    {**result, "feature_id": row["feature_id"]}
                )
        return {
            "refits": [
                {"omitted_unit": u, "unit_ids": sorted(roster - {u}), "rows": r}
                for u, r in by_unit.items()
            ]
        }
    variants = payload.get("refit_receipts", {})
    if not variants:
        return {}
    spec = digest([primary["kernel"], primary["review_design"]])
    donors = []
    for omit, ref in variants.items():
        p, rows = _actual_refit(
            ctx,
            db,
            primary,
            fit,
            ref,
            executable_digest(primary),
            primary["kernel"]["parameters"],
        )
        _verify_dropped_matrix(ctx, db, primary, p, omit)
        _, kept = design_evidence(ctx, db, p)
        donors.append(
            {
                "receipt_sha256": ref["receipt_sha256"],
                "primary_fit_sha256": digest(fit),
                "estimand_sha256": spec,
                "omitted_unit": omit,
                "units": kept,
                "rows": rows,
            }
        )
    return assemble_lodo_refits(
        full_fit={
            "receipt_sha256": digest(fit),
            "estimand_sha256": spec,
            "units": units,
            "rows": full,
        },
        donor_fits=donors,
    )


def _verify_dropped_matrix(ctx, db, primary, variant, omit):
    # A named deletion must be exactly the measured rows of the other donors.
    with assay_source(ctx, db, primary) as full, assay_source(ctx, db, variant) as sub:
        label = primary["review_design"]["biological_unit"]
        mask = full.obs[label].astype(str) != omit
        if not full.var.index.equals(sub.var.index) or not full.obs.loc[mask].equals(
            sub.obs
        ):
            raise OperationBlocked("probe_donor_roster_mismatch")
        positions = np.flatnonzero(mask)
        for start in range(0, len(positions), 128):
            a = full.subset(
                positions[start : start + 128].tolist(), max_bytes=32 << 20
            ).X
            b = sub.subset(
                range(start, min(start + 128, len(positions))), max_bytes=32 << 20
            ).X
            if (a != b).sum() != 0:
                raise OperationBlocked("probe_donor_matrix_mismatch")


def _same_conditioned_model(primary, variant, spec):
    if (
        variant["kernel"]["kernel_id"] != primary["kernel"]["kernel_id"]
        or executable_digest(variant) != executable_digest(primary)
        or variant["input_bindings"] != primary["input_bindings"]
    ):
        raise OperationBlocked("probe_conditioning_unverified")
    full = primary["kernel"]["parameters"]
    adjusted = variant["kernel"]["parameters"]
    name = spec.get("covariate")
    key = (
        "numeric_covariates"
        if "donor_key" in full or "numeric_covariates" in adjusted
        else "continuous_covariates"
    )
    if (
        not name
        or name in full.get(key, ())
        or adjusted != {**full, key: [*full.get(key, ()), name]}
    ):
        raise OperationBlocked("probe_conditioning_unverified")


def _check_measured_covariate(ctx, db, plan, spec, observations, probe):
    from ._sources import deadline
    from .answerability import _design_frame

    design = plan["review_design"]
    bound = (
        plan["input_bindings"].get("metadata") or plan["input_bindings"]["expression"]
    )
    if bound["artifact_id"] != design["metadata_artifact_id"]:
        raise OperationBlocked("probe_conditioning_unverified")
    record = ctx.artifact(plan["session_id"], bound["artifact_id"], bound["sha256"], db)
    arm, unit = design["contrast"]["factor"], design["biological_unit"]
    name = spec["covariate"]
    ids = None
    if record["ref"]["format"] == "h5ad":
        from .review_evidence import native_profile_mask

        with assay_source(ctx, db, plan) as source:
            mask = native_profile_mask(source, plan)
            if mask is not None:
                ids = set(source.obs.index[mask].astype(str))
    frame, reason, _ = _design_frame(
        ctx,
        plan["session_id"],
        design,
        [arm, name],
        deadline(),
        artifact=record,
        observation_ids=ids,
    )
    if reason or frame is None:
        raise OperationBlocked("probe_conditioning_unverified")
    metric = "library_size" if probe == "FP-DEPTH" else "cell_fraction"
    expected = {(r["unit_id"], r["arm"]): r[metric] for r in observations}
    observed = {
        (str(u), str(a)): float(x)
        for u, a, x in frame[[unit, arm, name]].itertuples(index=False, name=None)
    }
    if len(observed) != len(frame) or expected.keys() != observed.keys():
        raise OperationBlocked("probe_conditioning_unverified")
    transform = spec.get("covariate_transform", "identity")
    transforms = {"identity": float, "log": np.log, "log2": np.log2, "log1p": np.log1p}
    if transform not in transforms or not all(
        np.isclose(observed[k], transforms[transform](v), rtol=1e-10, atol=1e-12)
        for k, v in expected.items()
    ):
        raise OperationBlocked("probe_conditioning_unverified")


def _variants(ctx, db, primary, fit, payload, spec, probe):
    configured = spec.get("variants", {})
    evidence = payload.get("variant_receipts", {})
    if set(configured) != set(evidence) or not configured:
        raise OperationBlocked("verified_diagnostic_variants_required")
    out = {}
    for key, cfg in configured.items():
        p, rows = _actual_refit(
            ctx,
            db,
            primary,
            fit,
            evidence[key],
            cfg["executable_sha256"],
            cfg["parameters"],
        )
        actual = {k: r["sha256"] for k, r in p["input_bindings"].items()}
        if actual != cfg["input_sha256s"]:
            raise OperationBlocked("probe_refit_inputs_changed")
        if probe in {"FP-COMP", "FP-DEPTH"}:
            _same_conditioned_model(primary, p, spec)
        out[key] = rows
    return out


def postfit_data(ctx, db, primary, fit, spec, probe, payload, full, units):
    data = {"units": units, "full": full, "assay": primary["review_assay"]}
    if probe == "FP-NULL":
        if spec.get("null_source") == "donor_permutation":
            data.update(
                permutation_data(ctx, db, primary, fit, spec, payload, full, units)
            )
        elif primary.get("kernel", {}).get("kernel_id") == "scrna_sceptre":
            from .review_evidence import read_probe_payload

            result = read_probe_payload(
                ctx, db, primary["session_id"], fit["outputs"]["result"]
            )
            controls = [r for r in result["rows"] if r["role"] == "ntc"]
            family = [
                {
                    "test_id": digest([r["role"], r["guide_target"], r["gene"]]),
                    "control_id": r["guide_target"],
                }
                for r in controls
            ]
            data.update(
                null_source="non_targeting_control",
                control_family=family,
                control_results=[
                    {**key, "p_value": r["p_value"]}
                    for key, r in zip(family, controls, strict=True)
                ],
            )
        else:
            data.update(_control_data(ctx, db, primary, spec, full))
    elif probe == "FP-LODO":
        data.update(_lodo(ctx, db, primary, fit, full, units, payload))
    elif probe in {"FP-COMP", "FP-DEPTH"}:
        results = _variants(ctx, db, primary, fit, payload, spec, probe)
        with assay_source(ctx, db, primary) as source:
            obs = _aggregates(
                source,
                primary,
                [r["feature_id"] for r in full],
                spec.get("fraction_column") if probe == "FP-COMP" else None,
            )
        _check_measured_covariate(ctx, db, primary, spec, obs, probe)
        data.update(conditioned=results["conditioned"], observations=obs)
    elif probe == "FP-AMBIENT":
        data.update(_ambient_data(ctx, db, primary, fit, spec, payload, full))
    else:
        data["alternatives"] = _variants(ctx, db, primary, fit, payload, spec, probe)
    return data


def _ambient_data(ctx, db, primary, fit, spec, payload, full):
    sid = primary["session_id"]
    raw = spec.get("raw_droplets")
    if not raw:
        known = db.execute(
            """SELECT 1 FROM mcp_artifacts WHERE session_id=? AND
            json_extract(ref_json,'$.representation_class')='raw_reads_or_droplets'
            AND status='current'""",
            (sid,),
        ).fetchone()
        if known:
            raise OperationBlocked("raw_droplet_binding_required")
        return {"raw_droplet_matrix_available": False}
    record = ctx.artifact(sid, raw["artifact_id"], raw["sha256"], db)
    if record["ref"]["representation_class"] != "raw_reads_or_droplets":
        raise OperationBlocked("raw_droplet_binding_required")
    # Derive the empty profile on the same feature axis as the fitted family.
    features = [r["feature_id"] for r in full]
    with (
        assay_source(
            ctx, db, {**primary, "input_bindings": {"expression": raw}}
        ) as droplets,
        assay_source(ctx, db, primary) as cells,
    ):
        if not set(cells.obs.index) <= set(droplets.obs.index):
            raise OperationBlocked("raw_droplet_cohort_mismatch")
        positions = droplets.var.index.get_indexer(features)
        if (positions < 0).any():
            raise OperationBlocked("probe_feature_scope_unverified")
        profile = np.zeros(len(features), dtype=np.int64)
        for batch in droplets.iter_rows(features=positions.tolist(), block_rows=256):
            empty = ~batch.obs.index.isin(cells.obs.index)
            profile += np.asarray(batch.X[empty].sum(axis=0)).ravel().astype(np.int64)
    _verify_mask_sources(ctx, db, primary, fit, spec, payload)
    return {
        "raw_droplet_matrix_available": True,
        "empty_droplet_counts": dict(zip(features, profile.tolist(), strict=True)),
        **_variants(ctx, db, primary, fit, payload, spec, "FP-AMBIENT"),
    }


def permutation_data(ctx, db, primary, fit, spec, payload, full, units):
    design = primary["review_design"]
    factor = design["contrast"]["factor"]
    # A complex design needs its exchangeability structure encoded prospectively.
    if any(
        primary["kernel"]["parameters"].get(k)
        for k in (
            "categorical_covariates",
            "continuous_covariates",
            "numeric_covariates",
            "technical_factors",
        )
    ):
        raise OperationBlocked("permutation_exchangeability_unverified")
    schedule = spec.get("permutation_schedule", [])
    refs = payload.get("permutation_receipts", [])
    if len(schedule) != len(refs):
        raise OperationBlocked("permutation_schedule_mismatch")
    tested = [r["feature_id"] for r in full]
    assignments = []
    for scheduled, ref in zip(schedule, refs, strict=True):
        p, rows = _actual_refit(
            ctx,
            db,
            primary,
            fit,
            ref,
            executable_digest(primary),
            primary["kernel"]["parameters"],
        )
        with (
            assay_source(ctx, db, primary) as source,
            assay_source(ctx, db, p) as shuffled,
        ):
            if not source.var.index.equals(shuffled.var.index) or not source.obs.drop(
                columns=factor
            ).equals(shuffled.obs.drop(columns=factor)):
                raise OperationBlocked("permutation_cohort_mismatch")
            for start in range(0, source.shape[0], 128):
                ix = range(start, min(start + 128, source.shape[0]))
                if (source.subset(ix).X != shuffled.subset(ix).X).sum() != 0:
                    raise OperationBlocked("permutation_matrix_mismatch")
            groups = set(_membership(shuffled, design))
            if len(groups) != len({u for u, _ in groups}):
                raise OperationBlocked("permutation_exchangeability_unverified")
            arm_a = min(u["arm"] for u in units)
            assigned = sorted(u for u, a in groups if a == arm_a)
        if sorted(scheduled) != assigned:
            raise OperationBlocked("permutation_schedule_mismatch")
        assignments.append(
            {
                "arm_a_units": assigned,
                "p_values": {r["feature_id"]: r["p_value"] for r in rows},
            }
        )
    return {
        "null_source": "donor_permutation",
        "permutation_family": tested,
        "permutations": assignments,
    }


def _verify_mask_sources(ctx, db, primary, fit, spec, payload):
    from .review_evidence import read_probe_payload

    sid = primary["session_id"]
    for mask, cfg in spec["variants"].items():
        p, _ = _actual_refit(
            ctx,
            db,
            primary,
            fit,
            payload["variant_receipts"][mask],
            cfg["executable_sha256"],
            cfg["parameters"],
        )
        ref = p["input_bindings"]["expression"]
        artifact = ctx.artifact(sid, ref["artifact_id"], ref["sha256"], db)
        if not artifact["producer_step_id"]:
            raise OperationBlocked("probe_mask_provenance_required")
        creator = verified_receipt(
            ctx, sid, artifact["producer_step_id"], db, local_offline=True
        )
        plan = ctx.jobs.plan(sid, creator["plan_id"])
        operation = (plan.get("kernel") or {}).get("kernel_id")
        if (
            plan.get("execution_lane") != "tier1_curated"
            or primary["input_bindings"]["expression"]["sha256"]
            not in plan["session_roots"]
        ):
            raise OperationBlocked("probe_mask_provenance_required")
        if mask == "ambient_adjusted":
            if (
                operation != "scrna_ambient_decontamination"
                or artifact["ref"]["representation_class"] != "ambient_adjusted_counts"
            ):
                raise OperationBlocked("ambient_disposition_required")
        else:
            report = read_probe_payload(ctx, db, sid, creator["outputs"]["result"])
            method = "scDblFinder" if mask == "tight_doublet" else "DropletQC"
            if (
                report.get("mask_method") != method
                or report.get("masked_expression_sha256") != ref["sha256"]
            ):
                raise OperationBlocked("probe_mask_provenance_required")
