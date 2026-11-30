"""Actual saved tissue-image, spot, and cell-polygon plotting adapters.

Images are explicitly intrinsic raster context. Scientific overlays remain vector
geometry. No image registration, segmentation, expression normalization, tissue
identification, or inference is performed by these adapters.
"""

from __future__ import annotations

from copy import deepcopy
import math
import random

from .plot_palettes import NEUTRAL_SLATE, OKABE_ITO, OTHER_COLOR
from .scientific_plot_contract import finite_number, panel, require_fields, require_unique, row
from .scientific_plot_images import PHYSICAL_UNITS, validate_image_payload

MAX_SPATIAL_ROWS = 200_000
LARGE_SCALE_POINT_THRESHOLD = 50_000
LARGE_SCALE_TARGET_POINTS = 25_000
LARGE_SCALE_SEED = 9445
MAX_POLYGON_VERTICES = 512
MAX_TOTAL_VERTICES = 200_000
_MEMBERSHIP = ("sample_id", "section_id", "biological_unit_id", "coordinate_system_id", "registration_id")


def _spec(required, description, optional=""):
    return {"required": required.split(), "optional": [*optional.split(), "source_label"], "description": description}


CAPABILITIES = {
    "spatial_tissue_overlay": _spec(
        "image spots feature_id expression_unit coordinate_unit registration",
        "Original saved tissue PNG with genuine vector spots at registered physical coordinates; image context has no biological row count.",
        "spot_diameter tissue_mask sparkx_depth_diagnostic"),
    "spatial_segmentation": _spec(
        "cells segmentation coordinate_unit registration",
        "Actual saved closed cell polygons in physical coordinates, with optional original tissue PNG and optional saved expression.",
        "image feature_id expression_unit tissue_mask"),
}


def _text(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 500 or "\x00" in value:
        raise ValueError(f"{label} requires a bounded nonempty string")
    return value


def _scene(data):
    if not isinstance(data["coordinate_unit"], str) or data["coordinate_unit"] not in PHYSICAL_UNITS:
        raise ValueError("spatial physical coordinate units required")
    registration = data["registration"]
    require_fields(registration, ["id", "sample_id", "section_id", "biological_unit_id", "coordinate_system_id", "status", "method", "source_id"])
    for field, value in registration.items():
        _text(value, f"registration {field}")
    if registration["status"] != "registered":
        raise ValueError("saved registered physical coordinates required; registration is not inferred")
    membership = {field: registration["id" if field == "registration_id" else field] for field in _MEMBERSHIP}
    if "source_label" in data:
        _text(data["source_label"], "source label")
    return registration, membership


def _matching(record, membership, label):
    for field in _MEMBERSHIP:
        if record.get(field) != membership[field]:
            raise ValueError(f"{label} {field} must match the saved scene registration and biological membership")


def _image(data, membership):
    if "image" not in data:
        return []
    image = validate_image_payload(data["image"])
    identity = {**image["source"], "registration_id": image["registration_id"], "coordinate_system_id": image["coordinate_system_id"]}
    _matching(identity, membership, "image")
    if image["coordinate_unit"] != data["coordinate_unit"]:
        raise ValueError("image coordinate_unit must match the saved scene physical units")
    return [{"type": "image", "keys": [], "group": "tissue_reference", "role": "tissue_reference", "context": True, "image": deepcopy(image)}]


def _records(value, required, optional):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_SPATIAL_ROWS:
        raise ValueError("spatial source rows require a nonempty bounded list")
    for record in value:
        require_fields(record, ["id", *_MEMBERSHIP, *required], ["group", "status", "reason", "warnings", *optional])
        _text(record["id"], "spatial entity id")
        if "group" in record:
            _text(record["group"], "spatial group")
        warnings = record.get("warnings", [])
        if not isinstance(warnings, list) or len(warnings) > 100:
            raise ValueError("spatial warnings require a bounded list")
        for warning in warnings:
            _text(warning, "spatial warning")
        if not isinstance(record.get("status", "recorded"), str) or record.get("status", "recorded") not in {"recorded", "failed", "excluded", "unavailable"}:
            raise ValueError("unknown saved spatial status")
        if record.get("status", "recorded") != "recorded" and not record.get("reason"):
            raise ValueError("saved spatial failures require an explicit reason")
        if record.get("reason") is not None:
            _text(record["reason"], "saved spatial reason")
    require_unique([r["id"] for r in value], "spatial_entity_ids")
    return value


def _failure(record):
    return record.get("reason") if record.get("status", "recorded") != "recorded" or record.get("reason") else None


def _expression_settings(data, records, required=False):
    has_feature, has_unit = "feature_id" in data, "expression_unit" in data
    if has_feature != has_unit or (not has_feature and (required or any("expression" in r or "expression_reason" in r for r in records))):
        raise ValueError("saved expression requires both feature_id and expression_unit")
    if has_feature:
        _text(data["feature_id"], "expression feature_id")
        _text(data["expression_unit"], "expression_unit")
    return has_feature


def _expression(record, enabled):
    if not enabled:
        return None, None
    value = record.get("expression")
    reason = record.get("expression_reason")
    if reason is not None:
        _text(reason, "saved expression reason")
    if value is not None:
        value = finite_number(value)
        if reason is not None:
            raise ValueError("available expression cannot also have an unavailability reason")
    return value, (reason or "saved expression unavailable") if value is None else None


def _data_row(record, x, y, kind, data, expression, expression_reason, reason=None):
    details = {**deepcopy(record), "coordinate_unit": data["coordinate_unit"], "registration": deepcopy(data["registration"]),
               "feature_id": data.get("feature_id"), "expression_unit": data.get("expression_unit"),
               "expression": expression, "expression_reason": expression_reason,
               "expression_status": "absent" if "feature_id" not in data else "unavailable" if expression is None else "recorded"}
    if "segmentation" in data:
        details["segmentation"] = deepcopy(data["segmentation"])
    warnings = [*record.get("warnings", [])]
    if expression_reason:
        warnings.append("Expression unavailable: " + expression_reason)
    return row(record["id"], x, y, entity_kind=kind, group=record.get("group", ""), key=kind + ":" + record["id"],
               details=details, warnings=warnings, reason=reason, link={"kind": kind, "id": record["id"]})


def _color(values, data):
    return None if not values else {"label": data["feature_id"], "unit": data["expression_unit"], "palette": "viridis",
                                   "domain": [min(values), max(values)], "center": None}


def _finish(capability, data, rows, marks, values, extra_annotations, *, subsampling_disclosure=None):
    registration = data["registration"]
    image_present = "image" in data
    annotations = [
        "Equal physical aspect: one unit on x equals one unit on y; no independent axis stretching.",
        f"Saved registration {registration['id']}; coordinate system {registration['coordinate_system_id']}; method {registration['method']}; source {registration['source_id']}.",
        f"Sample {registration['sample_id']}; section {registration['section_id']}; biological unit {registration['biological_unit_id']}. Spots/cells are not independent biological replicates.",
        ("Tissue reference is an original intrinsic raster PNG; spots and segmentation boundaries are genuine vector overlays. Image context is retained through biological data filters and is not a biological row."
         if image_present else "Tissue image absent: actual saved segmentation boundaries are shown without an inferred image."),
        *extra_annotations,
    ]
    if image_present:
        image = data["image"]
        annotations.append(f"Image source {image['source']['id']} ({image['source']['kind']}); SHA-256 {image['sha256']}; {image['width']}×{image['height']} intrinsic pixels. Pixel edges use saved affine {image['pixel_to_data']}.")
    limitations = [
        "Rendering verifies supplied geometry and source consistency, not tissue identity, registration accuracy, segmentation accuracy, biological validity, or clinical readiness.",
        "Only saved geometry and saved expression are displayed; no segmentation, registration, normalization, uncertainty, or inference was generated.",
    ]
    if data.get("source_label"):
        limitations.append(data["source_label"])
    if image_present and data["image"]["source"]["kind"] == "synthetic":
        limitations.append("Synthetic tissue-reference pixels are software verification fixtures, not tissue observations.")
    unit = data["coordinate_unit"]
    title = "Saved tissue image and spatial expression" if capability == "spatial_tissue_overlay" else "Saved cell segmentation"
    return [panel(capability, title, rows, axes={"x": {"label": "Physical x", "unit": unit, "transform": "identity"},
        "y": {"label": "Physical y", "unit": unit, "transform": "identity"}}, marks=marks, color_scale=_color(values, data),
        annotations=annotations, limitations=limitations,
        epistemic_status="descriptive",
        evidence_level="L1",
        biological_unit_count=1,
        observation_count=len(rows),
        n_failed=sum(1 for r in rows if r["status"] == "excluded"),
        subsampling_disclosure=subsampling_disclosure,
        clinical_release_allowed=False)]


def _stratified_subsample_indices(items, key_fn, *, target=LARGE_SCALE_TARGET_POINTS, seed=LARGE_SCALE_SEED):
    n_total = len(items)
    if n_total <= LARGE_SCALE_POINT_THRESHOLD:
        return None
    strata = {}
    for idx, item in enumerate(items):
        strata.setdefault(key_fn(item), []).append(idx)
    rng = random.Random(seed)
    chosen = set()
    # Guarantee proportional allocation with >= 1 per stratum
    remainders = []
    for stratum_key in sorted(strata):
        members = strata[stratum_key]
        exact = target * len(members) / n_total
        take = min(len(members), max(1, int(math.floor(exact))))
        picked = rng.sample(members, take)
        chosen.update(picked)
        remainders.append((exact - take, stratum_key, [m for m in members if m not in chosen]))
    if len(chosen) < target:
        pool = [m for _, _, rest in sorted(remainders, reverse=True) for m in rest]
        extra = min(target - len(chosen), len(pool))
        if extra > 0:
            chosen.update(rng.sample(pool, extra))
    return chosen


def _sparkx_depth_panel(capability, data):
    records = data["sparkx_depth_diagnostic"]
    if not isinstance(records, list) or not records:
        raise ValueError("sparkx_depth_diagnostic must be a nonempty list")
    rows, marks = [], []
    confounded = 0
    for idx, rec in enumerate(records):
        require_fields(rec, ("gene_id", "unadjusted_q", "depth_conditioned_q"), ("id", "unadjusted_p", "depth_conditioned_p", "total_counts_correlation", "status", "reason"))
        gid = _text(rec["gene_id"], "sparkx gene_id")
        uq = finite_number(rec["unadjusted_q"], allow_none=True)
        dq = finite_number(rec["depth_conditioned_q"], allow_none=True)
        if uq is not None and not 0.0 <= uq <= 1.0:
            raise ValueError("sparkx unadjusted_q out of range")
        if dq is not None and not 0.0 <= dq <= 1.0:
            raise ValueError("sparkx depth_conditioned_q out of range")
        reason = _failure(rec)
        if reason is None and (uq is None or dq is None or uq == 0 or dq == 0):
            reason = rec.get("reason") or ("sparkx_q_zero_no_finite_neglog10" if (uq == 0 or dq == 0) else "sparkx_q_missing")
        x = None if reason else -math.log10(uq)
        y = None if reason else -math.log10(dq)
        is_confounded = bool(reason is None and uq <= 0.05 and dq > 0.05)
        if is_confounded:
            confounded += 1
        group = "Depth-confounded (unadj<=0.05, cond>0.05)" if is_confounded else "Consistent / non-SVG"
        r = row(
            rec.get("id", gid),
            x,
            y,
            entity_kind="gene",
            key=f"sparkx:{gid}:{idx}",
            group=group,
            reason=reason,
            link={"kind": "gene", "id": gid},
            details=deepcopy(rec),
        )
        rows.append(r)
        if reason is None:
            color = OKABE_ITO[5] if is_confounded else OKABE_ITO[0]
            marks.append({
                "type": "point",
                "keys": [r["key"]],
                "group": group,
                "x": x,
                "y": y,
                "radius": 4.0,
                "shape": "triangle" if is_confounded else "circle",
                "style": {"fill": color, "stroke": color},
            })
    finite_pts = [r for r in rows if r["x"] is not None and r["y"] is not None]
    if finite_pts:
        hi = max(max(r["x"], r["y"]) for r in finite_pts)
        marks.append({
            "type": "line",
            "keys": [r["key"] for r in finite_pts],
            "group": "Identity y = x",
            "x1": 0.0,
            "y1": 0.0,
            "x2": hi,
            "y2": hi,
            "style": {"stroke": NEUTRAL_SLATE, "stroke_width": 1.2, "dash": [4, 3]},
        })
    return panel(
        capability,
        "SPARK-X unadjusted vs depth-conditioned SVG significance",
        rows,
        panel_id=f"{capability}:sparkx_depth",
        marks=marks,
        axes={
            "x": {"label": "Unadjusted SPARK-X -log10(q)", "unit": "-log10(q)", "transform": "negative_log10"},
            "y": {"label": "Depth-conditioned -log10(q)", "unit": "-log10(q)", "transform": "negative_log10"},
        },
        reference_lines=[
            {"axis": "x", "value": -math.log10(0.05), "label": "q = 0.05"},
            {"axis": "y", "value": -math.log10(0.05), "label": "q = 0.05"},
        ],
        annotations=[
            f"Evaluated {len(records)} genes; {confounded} flagged as potential library-depth-confounded SVGs (unadjusted q<=0.05, depth-conditioned q>0.05).",
        ],
        limitations=[
            "Spatial SVG significance depends on total-count depth adjustment and tissue-mask scope.",
        ],
        epistemic_status="descriptive",
        evidence_level="L2",
        biological_unit_count=1,
        observation_count=len(records),
        tested_universe_size=len(records),
        n_failed=sum(1 for r in rows if r["status"] == "excluded"),
        clinical_release_allowed=False,
    )


def _tissue(data):
    _, membership = _scene(data)
    marks = _image(data, membership)
    records = _records(data["spots"], ["x", "y", "expression"], ["expression_reason", "tissue_mask"])
    _expression_settings(data, records, required=True)
    diameter = finite_number(data["spot_diameter"]) if "spot_diameter" in data else None
    if diameter is not None and diameter <= 0:
        raise ValueError("physical spot_diameter must be positive")
    mask_config = data.get("tissue_mask")
    mask_ids = set(mask_config) if isinstance(mask_config, list) else None
    masked_out = 0
    rows, valid_entries, values = [], [], []
    for record in records:
        _matching(record, membership, "spot")
        reason = _failure(record)
        if reason is None:
            if record.get("tissue_mask") is False or (mask_ids is not None and record["id"] not in mask_ids) or mask_config is False:
                reason = "off_tissue_background_masked"
                masked_out += 1
        x, y = finite_number(record["x"], allow_none=True), finite_number(record["y"], allow_none=True)
        if x is None or y is None:
            reason = reason or "saved spatial coordinates unavailable"
        expression, expression_reason = _expression(record, True)
        r = _data_row(record, None if reason else x, None if reason else y, "spot", data, expression, expression_reason, reason)
        if diameter is not None:
            r["details"]["spot_diameter"] = diameter
        rows.append(r)
        if reason:
            continue
        valid_entries.append((r, x, y, expression))

    chosen_idx = _stratified_subsample_indices(valid_entries, lambda item: item[0]["group"] or "spot")
    subsampling_disclosure = None
    if chosen_idx is not None:
        subsampling_disclosure = {
            "n_shown": len(chosen_idx),
            "n_total": len(valid_entries),
            "seed": LARGE_SCALE_SEED,
            "method": "deterministic_stratified_subsampling",
            "strata": "group",
        }
    for idx, (r, x, y, expression) in enumerate(valid_entries):
        if expression is not None:
            values.append(expression)
        if chosen_idx is not None and idx not in chosen_idx:
            continue
        mark = {"type": "point" if diameter is None else "ellipse", "keys": [r["key"]], "group": r["group"],
                "x": x, "y": y, "value": expression, "style": {"stroke": OKABE_ITO[7], "stroke_width": 0.8}}
        if diameter is None:
            mark["radius"] = 5
        else:
            mark.update(rx=diameter / 2, ry=diameter / 2)
        if expression is None:
            mark["style"]["fill"] = OTHER_COLOR
        marks.append(mark)
    extra = [
        "Missing expression retains saved spot geometry as neutral gray; failed/missing coordinates retain source rows and reasons without glyphs.",
        f"Saved physical spot diameter: {diameter:g} {data['coordinate_unit']}." if diameter is not None else "Spot radius is a display glyph size (5 pixels), not a measured physical capture diameter.",
    ]
    if mask_config is not None or any("tissue_mask" in rec for rec in records):
        extra.append(f"Tissue mask applied: {masked_out} off-tissue background spots excluded from overlay marks while retained in source rows.")
    if subsampling_disclosure is not None:
        extra.append(f"Large-scale display: {subsampling_disclosure['n_shown']} of {subsampling_disclosure['n_total']} finite spots shown (seed={LARGE_SCALE_SEED}).")
    panels_out = _finish("spatial_tissue_overlay", data, rows, marks, values, extra, subsampling_disclosure=subsampling_disclosure)
    if data.get("sparkx_depth_diagnostic") is not None:
        panels_out.append(_sparkx_depth_panel("spatial_tissue_overlay", data))
    return panels_out


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_intersect(a, b, c, d):
    if max(a[0], b[0]) < min(c[0], d[0]) or max(c[0], d[0]) < min(a[0], b[0]) or max(a[1], b[1]) < min(c[1], d[1]) or max(c[1], d[1]) < min(a[1], b[1]):
        return False
    p, q, r, s = _cross(a, b, c), _cross(a, b, d), _cross(c, d, a), _cross(c, d, b)
    return ((p <= 0 <= q) or (q <= 0 <= p)) and ((r <= 0 <= s) or (s <= 0 <= r))


def _polygon(value):
    if not isinstance(value, list) or not 4 <= len(value) <= MAX_POLYGON_VERTICES:
        raise ValueError("segmentation requires a bounded saved closed polygon")
    points = []
    for point in value:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValueError("segmentation polygon coordinate pair required")
        points.append([finite_number(point[0]), finite_number(point[1])])
    if points[0] != points[-1]:
        raise ValueError("saved segmentation polygon must be explicitly closed")
    if len({tuple(point) for point in points[:-1]}) != len(points) - 1:
        raise ValueError("segmentation polygon has repeated vertices")
    # Translate before area/centroid calculations to avoid cancellation at large
    # physical offsets. The saved vertices, not a fitted boundary, remain marks.
    ox, oy = points[0]
    local = [[x - ox, y - oy] for x, y in points]
    crosses = [a[0] * b[1] - b[0] * a[1] for a, b in zip(local, local[1:])]
    area2 = math.fsum(crosses)
    if not math.isfinite(area2) or area2 == 0:
        raise ValueError("segmentation polygon must have finite nonzero area")
    n = len(points) - 1
    for i in range(n):
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            if _segments_intersect(local[i], local[i + 1], local[j], local[j + 1]):
                raise ValueError("segmentation polygon self-intersects")
    x = ox + math.fsum((a[0] + b[0]) * cross for a, b, cross in zip(local, local[1:], crosses)) / (3 * area2)
    y = oy + math.fsum((a[1] + b[1]) * cross for a, b, cross in zip(local, local[1:], crosses)) / (3 * area2)
    return points, finite_number(x), finite_number(y), abs(area2) / 2


def _segmentation(data):
    _, membership = _scene(data)
    saved = data["segmentation"]
    require_fields(saved, ["id", *_MEMBERSHIP, "method", "source_id", "status"])
    for field, value in saved.items():
        _text(value, "segmentation " + field)
    _matching(saved, membership, "segmentation")
    if saved["status"] != "saved":
        raise ValueError("segmentation must be a saved output; no new segmentation is inferred")
    records = _records(data["cells"], ["polygon", "segmentation_id"], ["expression", "expression_reason", "tissue_mask"])
    enabled = _expression_settings(data, records)
    total_vertices = sum(len(r["polygon"]) for r in records if isinstance(r["polygon"], list))
    if total_vertices > MAX_TOTAL_VERTICES:
        raise ValueError("segmentation total vertex budget exceeded")
    mask_config = data.get("tissue_mask")
    mask_ids = set(mask_config) if isinstance(mask_config, list) else None
    masked_out = 0
    marks, rows, values = _image(data, membership), [], []
    for record in records:
        _matching(record, membership, "cell")
        if record["segmentation_id"] != saved["id"]:
            raise ValueError("cell segmentation_id must match the saved segmentation source")
        reason = _failure(record)
        if reason is None:
            if record.get("tissue_mask") is False or (mask_ids is not None and record["id"] not in mask_ids) or mask_config is False:
                reason = "off_tissue_background_masked"
                masked_out += 1
        points, x, y, area = None, None, None, None
        if record["polygon"] is None:
            reason = reason or "saved segmentation polygon unavailable"
        elif not reason:
            points, x, y, area = _polygon(record["polygon"])
        expression, expression_reason = _expression(record, enabled)
        r = _data_row(record, x, y, "cell", data, expression, expression_reason, reason)
        r["details"].update(polygon_area=area, polygon_area_unit=data["coordinate_unit"] + "²", row_coordinate="descriptive polygon area centroid")
        rows.append(r)
        if reason:
            continue
        mark = {"type": "polygon", "keys": [r["key"]], "group": r["group"], "points": points,
                "style": {"stroke": OKABE_ITO[7], "stroke_width": 1, "opacity": 0.65}}
        if enabled:
            mark["value"] = expression
        if expression is None:
            mark["style"]["fill"] = OTHER_COLOR if enabled else "none"
        else:
            values.append(expression)
        marks.append(mark)
    extra = [
        f"Saved segmentation {saved['id']}; method {saved['method']}; source {saved['source_id']}. Each mark preserves its complete saved exterior polygon; holes are not inferred.",
        "Row coordinates are descriptive polygon area centroids for selection; displayed boundaries are the exact saved vertices.",
        "Missing expression retains saved polygons as neutral gray; failed segmentations retain rows and reasons without fabricated boundaries." if enabled else "Expression absent: only saved segmentation boundaries are shown; no expression color scale is implied.",
    ]
    if mask_config is not None or any("tissue_mask" in rec for rec in records):
        extra.append(f"Tissue mask applied: {masked_out} off-tissue cells excluded from segmentation marks while retained in source rows.")
    return _finish("spatial_segmentation", data, rows, marks, values, extra)


def build_panels(capability, data):
    """Prepare saved spatial geometry with strict image/source/registration binding."""
    if not isinstance(capability, str) or capability not in CAPABILITIES:
        raise ValueError("unknown spatial plot capability: " + str(capability))
    spec = CAPABILITIES[capability]
    require_fields(data, spec["required"], spec["optional"])
    return _tissue(data) if capability == "spatial_tissue_overlay" else _segmentation(data)
