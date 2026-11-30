"""Source-linked scatter marginals and descriptive measured-variable correlations.

Coordinates/columns are saved values with an explicit already-applied transform.
Only histogram counts/densities and Pearson coefficients are calculated here;
there is no imputation, model fitting, significance test or replication claim.
"""
from __future__ import annotations

from bisect import bisect_right
from copy import deepcopy
import math

from .plot_palettes import NEUTRAL_LIGHT, OKABE_ITO
from .scientific_plot_contract import (
    finite_number, panel, point_marks, require_fields, require_unique, row,
)


CAPABILITIES = {
    "scatter_marginals": {
        "required": ["x_measurement", "y_measurement", "rows", "x_bin_edges", "y_bin_edges", "histogram_scale"],
        "optional": [],
        "description": "Actual saved joint scatter and independently complete X/Y marginal histograms, with explicit full-range bins, count/density convention and typed observation links.",
    },
    "measurement_correlation": {
        "required": ["mode", "observation_kind", "measurements", "observations", "missingness_policy"],
        "optional": ["saved_matrix"],
        "description": "Descriptive Pearson r among actual named saved measurement columns, retaining exact pair members/denominators and null constant or insufficient pairs; optional saved coefficients are checked against the observations.",
    },
    "donor_forensics": {
        "required": ["samples", "concordance_matrix", "donor_ids"],
        "optional": ["freemix_threshold", "metric_definition", "source_label"],
        "description": "VerifyBamID2 / MBV sample-by-donor genotype concordance heatmap and FREEMIX contamination diagnostics; donor identity vs sample custody.",
    },
}

_LIMITATIONS = [
    "Descriptive plotting calculations do not establish biological or clinical validity.",
    "Observation IDs and counts do not establish independent biological replication.",
]
_STATUSES = {"recorded", "failed", "missing", "excluded"}


def _text(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 2000 or "\x00" in value:
        raise ValueError(label + " must be a bounded nonempty string")
    return value


def _records(value, label, maximum=100_000):
    if not isinstance(value, list) or not 0 < len(value) <= maximum:
        raise ValueError(label + " must be a nonempty bounded list")
    return value


def _measurement(value):
    require_fields(value, ["id", "name", "unit", "declared_transform"])
    for key in value:
        _text(value[key], "measurement " + key)
    return value


def _identity(source):
    _text(source["id"], "observation ID")
    _text(source["key"], "source key")
    if not isinstance(source["group"], str) or len(source["group"]) > 2000:
        raise ValueError("group must be a bounded string")
    if source["status"] not in _STATUSES:
        raise ValueError("explicit recorded, failed, missing or excluded status required")
    if "reason" in source:
        _text(source["reason"], "source reason")
    if "details" in source and not isinstance(source["details"], dict):
        raise ValueError("source details must be an object")


def _source_row(source, kind, x=None, y=None, *, details=None, missing_reason="saved_coordinate_missing"):
    reason = None
    if source["status"] != "recorded":
        x = y = None
        reason = source.get("reason") or "saved_status_" + source["status"]
    elif x is None or y is None:
        reason = source.get("reason") or missing_reason
    return row(source["id"], x, y, entity_kind=kind, key=source["key"], group=source["group"],
               reason=reason, link={"kind": kind, "id": source["id"]},
               details={"source": deepcopy(source), "source_status": source["status"], **deepcopy(details or {})})


def _axis(measurement):
    return {"label": measurement["name"], "unit": measurement["unit"], "transform": measurement["declared_transform"]}


def _new_key(prefix, used):
    key = prefix
    while key in used:
        key += ":derived"
    used.add(key)
    return key


def _edges(value, coordinates):
    edges = [finite_number(v) for v in _records(value, "histogram edges", 1001)]
    if len(edges) < 2 or any(b <= a or not math.isfinite(b - a) for a, b in zip(edges, edges[1:])):
        raise ValueError("histogram edges must be finite and strictly increasing with finite widths")
    if any(v < edges[0] or v > edges[-1] for v in coordinates):
        raise ValueError("histogram bins must cover the full valid marginal range")
    return edges


def _bio_unit_count_from_sources(sources, default_kind=None):
    units = set()
    for s in sources:
        kind = s.get("entity_kind", default_kind)
        details = s.get("details") if isinstance(s.get("details"), dict) else {}
        if details.get("biological_unit_id"):
            units.add(str(details["biological_unit_id"]))
        elif details.get("donor_id"):
            units.add(str(details["donor_id"]))
        elif kind in {"donor", "biological_unit"}:
            units.add(str(s["id"]))
    return len(units)


def _marginal(capability, data, axis):
    measurement = data[axis + "_measurement"]
    sources = data["rows"]
    valid = [s for s in sources if s["status"] == "recorded" and s[axis] is not None]
    edges = _edges(data[axis + "_bin_edges"], [s[axis] for s in valid])
    bins = [[] for _ in edges[:-1]]
    for source in valid:
        bins[min(len(bins) - 1, bisect_right(edges, source[axis]) - 1)].append(source)
    n = len(valid)
    density = data["histogram_scale"] == "density"
    heights = [(len(members) / n / (right - left) if n else None) if density else float(len(members))
               for left, right, members in zip(edges, edges[1:], bins)]
    details = {"measurement": measurement, "histogram_scale": data["histogram_scale"], "bin_edges": edges,
               "marginal_n": n, "bin_convention": "left-inclusive, right-exclusive; final bin right-inclusive"}
    source_bins = {s["key"]: i for i, members in enumerate(bins) for s in members}
    rows = [_source_row(s, s["entity_kind"], s[axis], heights[source_bins[s["key"]]] if s["key"] in source_bins else None,
                        details={**details, "bin_index": source_bins.get(s["key"])}) for s in sources]
    used = {r["key"] for r in rows}
    marks = []
    for i, (left, right, members, height) in enumerate(zip(edges, edges[1:], bins, heights)):
        key = _new_key("marginal:" + axis + ":bin:" + str(i), used)
        member_keys = [s["key"] for s in members]
        rows.append(row(key, left + (right - left) / 2 if height is not None else None, height,
                        entity_kind="bin", key=key, group="All observations", reason="no_valid_marginal_values" if height is None else None,
                        details={**details, "count": len(members), "left_edge": left, "right_edge": right,
                                 "right_edge_inclusive": i == len(bins) - 1, "member_keys": member_keys,
                                 "member_links": [{"kind": s["entity_kind"], "id": s["id"]} for s in members]}))
        if height is not None:
            marks.append({"type": "rect", "keys": [key] + member_keys, "group": "All observations", "x": left,
                          "y": 0., "width": right - left, "height": height, "style": {"fill": OKABE_ITO[0], "opacity": .7}})
    yunit = "probability_density_per_" + measurement["unit"] if density else "observations_per_bin"
    return panel(capability, measurement["name"] + " marginal distribution", rows,
                 panel_id=capability + ":" + axis + "-marginal", marks=marks,
                 axes={"x": _axis(measurement), "y": {"label": "Probability density" if density else "Observation count", "unit": yunit, "transform": "identity"}},
                 annotations=[f"{n} valid {axis.upper()} observations contribute, independently of availability of the other coordinate.",
                              "Saved values already reflect the declared transform; no additional transform is applied.",
                              "Bins cover the full valid range: left-inclusive/right-exclusive, with the final right edge included.",
                              "Density = count / (marginal n × bin width); area integrates to 1 when n > 0." if density else "Height is observation count per bin; no density scaling."],
                 limitations=_LIMITATIONS,
                 epistemic_status="descriptive",
                 evidence_level="L1",
                 biological_unit_count=_bio_unit_count_from_sources(sources),
                 observation_count=len(sources),
                 n_failed=sum(1 for s in sources if s["status"] != "recorded" or s[axis] is None),
                 clinical_release_allowed=False)


def _scatter(capability, data):
    for axis in ("x", "y"):
        _measurement(data[axis + "_measurement"])
    if data["histogram_scale"] not in {"count", "density"}:
        raise ValueError("histogram_scale must explicitly be count or density")
    sources = _records(data["rows"], "scatter rows")
    typed_ids = set()
    for source in sources:
        require_fields(source, ["id", "key", "entity_kind", "x", "y", "group", "status"], ["reason", "details"])
        _identity(source)
        _text(source["entity_kind"], "observation kind")
        identity = (source["entity_kind"], source["id"])
        if identity in typed_ids:
            raise ValueError("scatter typed observation identities must be unique")
        typed_ids.add(identity)
        for axis in ("x", "y"):
            finite_number(source[axis], allow_none=True)
    require_unique([s["key"] for s in sources], "source keys")
    rows = [_source_row(s, s["entity_kind"], s["x"], s["y"],
                        details={"x_measurement": data["x_measurement"], "y_measurement": data["y_measurement"]}) for s in sources]
    joint = panel(capability, data["x_measurement"]["name"] + " versus " + data["y_measurement"]["name"], rows,
                  panel_id=capability + ":joint", axes={"x": _axis(data["x_measurement"]), "y": _axis(data["y_measurement"])},
                  marks=point_marks(rows), annotations=["Joint points require both saved coordinates; companions include every valid individual coordinate.",
                      "Saved values already reflect each declared transform; no additional transform is applied."], limitations=_LIMITATIONS,
                  epistemic_status="descriptive",
                  evidence_level="L1",
                  biological_unit_count=_bio_unit_count_from_sources(sources),
                  observation_count=len(sources),
                  n_failed=sum(1 for r in rows if r["status"] == "excluded"),
                  clinical_release_allowed=False)
    return [joint, _marginal(capability, data, "x"), _marginal(capability, data, "y")]


def _pearson(pairs):
    if len(pairs) < 2:
        return None, "insufficient_pairs"
    # Scaling before centering avoids overflow without changing Pearson r.
    xscale = max(abs(x) for x, _ in pairs) or 1.
    yscale = max(abs(y) for _, y in pairs) or 1.
    xs = [x / xscale for x, _ in pairs]
    ys = [y / yscale for _, y in pairs]
    xmean, ymean = math.fsum(xs) / len(xs), math.fsum(ys) / len(ys)
    dx, dy = [x - xmean for x in xs], [y - ymean for y in ys]
    xx, yy = math.fsum(x * x for x in dx), math.fsum(y * y for y in dy)
    if xx == 0 or yy == 0:
        return None, "constant_measurement"
    value = math.fsum(x * y for x, y in zip(dx, dy)) / math.sqrt(xx) / math.sqrt(yy)
    return max(-1., min(1., value)), None


def _saved_matrix(data, ids):
    saved = data.get("saved_matrix")
    if data["mode"] == "observations":
        if saved is not None:
            raise ValueError("saved_matrix requires validated_saved_matrix mode")
        return None
    if data["mode"] != "validated_saved_matrix":
        raise ValueError("correlation mode must be observations or validated_saved_matrix")
    require_fields(saved, ["variable_ids", "values", "pair_member_ids", "definition", "evidence_id"])
    if saved["variable_ids"] != ids or saved["definition"] != "pearson_r_across_observations":
        raise ValueError("saved correlation must describe the actual measured variables across observations")
    _text(saved["evidence_id"], "saved matrix evidence ID")
    for name in ("values", "pair_member_ids"):
        if not isinstance(saved[name], list) or len(saved[name]) != len(ids) or any(not isinstance(r, list) or len(r) != len(ids) for r in saved[name]):
            raise ValueError("saved correlation matrix dimensions do not match measurement definitions")
    return saved


def _correlation(capability, data):
    kind = _text(data["observation_kind"], "observation kind")
    measurements = [_measurement(m) for m in _records(data["measurements"], "measurements", 32)]
    ids = require_unique([m["id"] for m in measurements], "measurement IDs")
    if data["missingness_policy"] not in {"pairwise_complete", "complete_case"}:
        raise ValueError("declare pairwise_complete or complete_case missingness_policy; no imputation")
    sources = _records(data["observations"], "observations")
    if len(sources) * len(ids) ** 2 > 1_000_000:
        raise ValueError("explicit correlation pair-membership budget exceeded")
    for source in sources:
        require_fields(source, ["id", "key", "values", "group", "status"], ["reason", "details"])
        _identity(source)
        require_fields(source["values"], ids)
        for name in ids:
            finite_number(source["values"][name], allow_none=True)
    require_unique([s["key"] for s in sources], "source keys")
    require_unique([s["id"] for s in sources], "observation IDs")
    saved = _saved_matrix(data, ids)
    rows = [_source_row(s, kind, details={"measurements": measurements},
                        missing_reason="source_observation_retained_in_aggregate") for s in sources]
    used = {r["key"] for r in rows}
    eligible = [s for s in sources if s["status"] == "recorded" and
                (data["missingness_policy"] != "complete_case" or all(s["values"][name] is not None for name in ids))]
    marks = []
    for i, left in enumerate(measurements):
        for j, right in enumerate(measurements):
            members = [s for s in eligible if s["values"][left["id"]] is not None and s["values"][right["id"]] is not None]
            coefficient, reason = _pearson([(s["values"][left["id"]], s["values"][right["id"]]) for s in members])
            detail = {"left_measurement": left, "right_measurement": right, "pearson_r": coefficient,
                      "n_pairs": len(members), "pair_member_ids": [s["id"] for s in members],
                      "pair_member_keys": [s["key"] for s in members],
                      "pair_member_links": [{"kind": kind, "id": s["id"]} for s in members],
                      "missingness_policy": data["missingness_policy"], "observation_kind": kind,
                      "source_observations": len(sources), "excluded_observations": len(sources) - len(members),
                      "definition": "pearson_r_across_observations", "null_reason": reason}
            if saved is not None:
                value = finite_number(saved["values"][i][j], allow_none=True)
                if (value is None) != (coefficient is None) or (value is not None and (not -1 <= value <= 1 or not math.isclose(value, coefficient, rel_tol=1e-12, abs_tol=1e-12))):
                    raise ValueError("saved Pearson coefficient disagrees with actual valid measurement pairs")
                if saved["pair_member_ids"][i][j] != detail["pair_member_ids"]:
                    raise ValueError("saved pair membership disagrees with actual observations and policy")
                detail["saved_entry"] = {"pearson_r": saved["values"][i][j], "pair_member_ids": saved["pair_member_ids"][i][j]}
                detail["saved_matrix_evidence_id"] = saved["evidence_id"]
                detail["saved_matrix_validation"] = "recomputed_from_saved_observations; absolute/relative tolerance 1e-12"
            key = _new_key(f"measurement-pair:{i}:{j}", used)
            rows.append(row(key, float(j) if coefficient is not None else None, float(i) if coefficient is not None else None,
                            entity_kind="measurement_pair", key=key, details=detail, reason=reason))
            marks.append({"type": "rect", "keys": [key] + detail["pair_member_keys"], "group": "Pearson r", "x": j - .48,
                          "y": i - .48, "width": .96, "height": .96, "value": coefficient,
                          "style": {"fill": NEUTRAL_LIGHT} if coefficient is None else {}})
            marks.append({"type": "text", "keys": [key], "group": "Pearson r", "x": float(j), "y": float(i),
                          "text": "NA" if coefficient is None else f"{coefficient:.2f}", "anchor": "middle"})
    names = [m["name"] for m in measurements]
    axes = {axis: {"label": "Measured variable", "unit": "measurement", "transform": "identity"} for axis in ("x", "y")}
    return [panel(capability, "Measured-variable Pearson correlation", rows, marks=marks, axes=axes,
                  x_categories=names, y_categories=names,
                  color_scale={"label": "Pearson r", "unit": "correlation", "palette": "RdBu_r", "domain": [-1., 1.], "center": 0},
                  annotations=[f"{len(sources)} saved {kind} observations; missingness policy: {data['missingness_policy']}.",
                               "Exact valid pair members and denominators are retained for every coefficient, including the diagonal.",
                               "Constant or fewer-than-two-pair results remain null (NA); columns already reflect their declared transforms.",
                               "Saved coefficients validated against actual observations." if saved else "Pearson coefficients calculated descriptively from the saved measurement columns."],
                  limitations=_LIMITATIONS + ["Descriptive association only: no p-values, causal claim or claim of independent biological replication."],
                  epistemic_status="descriptive",
                  evidence_level="L1",
                  biological_unit_count=_bio_unit_count_from_sources(sources, default_kind=kind),
                  observation_count=len(sources),
                  tested_universe_size=len(measurements),
                  n_failed=sum(1 for r in rows if r["status"] == "excluded"),
                  clinical_release_allowed=False)]


def _donor_forensics(capability, data):
    donor_ids = _records(data["donor_ids"], "donor_ids", 256)
    for donor_id in donor_ids:
        _text(donor_id, "donor_id")
    require_unique(donor_ids, "donor_ids")
    samples = _records(data["samples"], "samples", 1024)
    for sample in samples:
        require_fields(
            sample,
            ["id", "sample_id", "declared_donor_id", "freemix"],
            ["status", "reason", "warnings", "details"],
        )
        _text(sample["id"], "sample id")
        _text(sample["sample_id"], "sample_id")
        _text(sample["declared_donor_id"], "declared_donor_id")
        status = sample.get("status", "recorded")
        if status not in _STATUSES:
            raise ValueError("donor_forensics sample status must be recorded, failed, missing, or excluded")
        if status != "recorded" and not sample.get("reason"):
            raise ValueError("donor_forensics non-recorded sample requires explicit reason")
        if sample.get("reason") is not None:
            _text(sample["reason"], "sample reason")
        freemix = finite_number(sample["freemix"], allow_none=True)
        if freemix is not None and not 0.0 <= freemix <= 1.0:
            raise ValueError("freemix contamination fraction must be in [0, 1]")
    require_unique([s["id"] for s in samples], "sample ids")
    require_unique([s["sample_id"] for s in samples], "sample_ids")

    matrix = data["concordance_matrix"]
    if (
        not isinstance(matrix, list)
        or len(matrix) != len(samples)
        or any(not isinstance(row_vals, list) or len(row_vals) != len(donor_ids) for row_vals in matrix)
    ):
        raise ValueError("concordance_matrix dimensions must match len(samples) x len(donor_ids)")

    threshold = data.get("freemix_threshold")
    if threshold is not None:
        threshold = finite_number(threshold)
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("freemix_threshold must be in [0, 1]")
    metric_def = _text(data["metric_definition"], "metric_definition") if "metric_definition" in data else "Genotype concordance fraction"
    source_label = _text(data["source_label"], "source_label") if "source_label" in data else None

    # Panel 1: sample x donor genotype concordance heatmap
    heat_rows, heat_marks = [], []
    swap_suspects = []
    for i, sample in enumerate(samples):
        row_vals = [finite_number(v, allow_none=True) for v in matrix[i]]
        if any(v is not None and not 0.0 <= v <= 1.0 for v in row_vals):
            raise ValueError("concordance_matrix entries must be in [0, 1]")
        sample_status = sample.get("status", "recorded")
        best_idx = None
        best_val = -1.0
        for j, val in enumerate(row_vals):
            if val is not None and val > best_val:
                best_val = val
                best_idx = j
        best_donor = donor_ids[best_idx] if best_idx is not None else None
        is_swap = best_donor is not None and best_donor != sample["declared_donor_id"]
        if is_swap:
            swap_suspects.append(f"{sample['sample_id']} (declared={sample['declared_donor_id']}, best={best_donor})")
        for j, donor_id in enumerate(donor_ids):
            val = row_vals[j] if sample_status == "recorded" else None
            reason = (
                sample.get("reason") or f"saved_status_{sample_status}"
                if sample_status != "recorded"
                else ("saved_genotype_concordance_unavailable" if val is None else None)
            )
            key = f"concordance:{sample['sample_id']}:{donor_id}"
            is_declared = donor_id == sample["declared_donor_id"]
            r = row(
                f"{sample['sample_id']}:{donor_id}",
                float(j) if reason is None else None,
                float(i) if reason is None else None,
                entity_kind="sample",
                key=key,
                group="Declared match" if is_declared else "Other donor",
                reason=reason,
                link={"kind": "sample", "id": sample["sample_id"]},
                details={
                    "sample_id": sample["sample_id"],
                    "donor_id": donor_id,
                    "declared_donor_id": sample["declared_donor_id"],
                    "is_declared_donor": is_declared,
                    "best_matching_donor": best_donor,
                    "swap_suspected": is_swap,
                    "concordance": val,
                    "metric_definition": metric_def,
                },
            )
            heat_rows.append(r)
            if reason is None:
                mark = {
                    "type": "rect",
                    "keys": [key],
                    "group": r["group"],
                    "x": j - 0.48,
                    "y": i - 0.48,
                    "width": 0.96,
                    "height": 0.96,
                    "value": val,
                }
                if is_declared:
                    mark["style"] = {"stroke": OKABE_ITO[7], "stroke_width": 1.6}
                heat_marks.append(mark)
    heat_notes = [
        f"{len(samples)} samples checked against {len(donor_ids)} declared donor genotypes ({metric_def}).",
        "Black-bordered cells mark each sample's declared donor identity; sample labels alone do not authenticate biological identity.",
    ]
    if swap_suspects:
        heat_notes.append("Potential donor-sample discordance flagged for: " + "; ".join(swap_suspects[:10]) + ".")
    heat_limits = [
        *_LIMITATIONS,
        "Genotype concordance and FREEMIX are forensic custody checks; they do not establish clinical or biological validity.",
    ]
    if source_label:
        heat_limits.append(f"Supplied source label: {source_label}; this is not independent scientific validation.")

    concordance_panel = panel(
        capability,
        "Sample-by-donor genotype concordance",
        heat_rows,
        panel_id=f"{capability}:concordance",
        marks=heat_marks,
        x_categories=list(donor_ids),
        y_categories=[s["sample_id"] for s in samples],
        axes={
            "x": {"label": "Donor genotype ID", "unit": "donor", "transform": "categorical"},
            "y": {"label": "Sample ID", "unit": "sample", "transform": "categorical"},
        },
        color_scale={"label": metric_def, "unit": "fraction", "palette": "viridis", "domain": [0.0, 1.0], "center": None},
        annotations=heat_notes,
        limitations=heat_limits,
        epistemic_status="descriptive",
        evidence_level="L1",
        biological_unit_count=len(donor_ids),
        observation_count=len(samples),
        tested_universe_size=len(donor_ids),
        n_failed=sum(1 for r in heat_rows if r["status"] == "excluded"),
        clinical_release_allowed=False,
    )

    # Panel 2: FREEMIX contamination lollipop/dot plot
    contam_rows, contam_marks = [], []
    flagged_samples = []
    for i, sample in enumerate(samples):
        sample_status = sample.get("status", "recorded")
        freemix = finite_number(sample["freemix"], allow_none=True) if sample_status == "recorded" else None
        reason = (
            sample.get("reason") or f"saved_status_{sample_status}"
            if sample_status != "recorded"
            else ("saved_freemix_unavailable" if freemix is None else None)
        )
        flagged = bool(freemix is not None and threshold is not None and freemix > threshold)
        if flagged:
            flagged_samples.append(sample["sample_id"])
        group = "Flagged (> threshold)" if flagged else "Within threshold"
        key = f"freemix:{sample['sample_id']}"
        r = row(
            sample["sample_id"],
            freemix if reason is None else None,
            float(i) if reason is None else None,
            entity_kind="sample",
            key=key,
            group=group,
            reason=reason,
            link={"kind": "sample", "id": sample["sample_id"]},
            details={
                **deepcopy(sample),
                "freemix": freemix,
                "freemix_threshold": threshold,
                "flagged_contamination": flagged,
            },
        )
        contam_rows.append(r)
        if reason is None:
            color = OKABE_ITO[5] if flagged else OKABE_ITO[0]
            contam_marks.append({
                "type": "line",
                "keys": [key],
                "group": group,
                "x1": 0.0,
                "y1": float(i),
                "x2": freemix,
                "y2": float(i),
                "style": {"stroke": color, "stroke_width": 1.8},
            })
            contam_marks.append({
                "type": "point",
                "keys": [key],
                "group": group,
                "x": freemix,
                "y": float(i),
                "radius": 4.5,
                "shape": "triangle" if flagged else "circle",
                "style": {"fill": color, "stroke": color},
            })
    ref_lines = []
    contam_notes = [f"FREEMIX contamination estimates across {len(samples)} saved samples."]
    if threshold is not None:
        ref_lines.append({"axis": "x", "value": threshold, "label": f"FREEMIX threshold ({threshold:g})"})
        contam_notes.append(f"Flagged samples above {threshold:g}: {len(flagged_samples)}.")
    else:
        contam_notes.append("No contamination cutoff threshold was supplied; points show raw saved FREEMIX fractions.")

    contamination_panel = panel(
        capability,
        "Per-sample FREEMIX contamination estimate",
        contam_rows,
        panel_id=f"{capability}:contamination",
        marks=contam_marks,
        y_categories=[s["sample_id"] for s in samples],
        axes={
            "x": {"label": "FREEMIX contamination estimate", "unit": "fraction", "transform": "identity"},
            "y": {"label": "Sample ID", "unit": "sample", "transform": "categorical"},
        },
        reference_lines=ref_lines,
        annotations=contam_notes,
        limitations=heat_limits,
        epistemic_status="descriptive",
        evidence_level="L1",
        biological_unit_count=len(donor_ids),
        observation_count=len(samples),
        tested_universe_size=len(donor_ids),
        n_failed=sum(1 for r in contam_rows if r["status"] == "excluded"),
        clinical_release_allowed=False,
    )
    return [concordance_panel, contamination_panel]


def build_panels(capability, data):
    """Strict saved-input adapter; public synthetic examples are in fixture_packets()."""
    if capability not in CAPABILITIES:
        raise ValueError("unknown diagnostic plotting capability")
    spec = CAPABILITIES[capability]
    require_fields(data, spec["required"], spec["optional"])
    return {
        "scatter_marginals": _scatter,
        "measurement_correlation": _correlation,
        "donor_forensics": _donor_forensics,
    }[capability](capability, deepcopy(data))
