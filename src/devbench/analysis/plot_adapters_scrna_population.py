"""Bounded descriptive figures from saved supplied-population metadata.

No expression array is consumed and no model, contrast, rank or significance
test is computed. Biological unit names remain declarations, not authenticated
independent replicates. The trusted artifact reader owns run/receipt custody.
"""

from __future__ import annotations

import json
import math
import re
from copy import deepcopy

from devbench.core.population_contract import content_sha256, validate_population_spec

from .plot_palettes import (
    NEUTRAL_LIGHT,
    NEUTRAL_SLATE,
    OKABE_ITO,
    OTHER_COLOR,
    collapse_categories,
    diverging_bounds,
)
from .scientific_plot_contract import (
    finite_number,
    interval_marks,
    matrix_panel,
    panel,
    require_fields,
    require_unique,
    row,
)

FORMATS = frozenset(
    "devbench.scrna-population-" + name + "/1"
    for name in ("audit", "design", "pseudobulk", "contrast", "summary")
)
_CONTRAST_RESULT_FORMATS = {
    "devbench.scrna-population-contrast/1",
    "devbench.scrna-population-contrast/2",
}
_FIELDS = (
    "populations",
    "stages",
    "biological_unit_column",
    "biological_unit_levels",
    "profiles",
    "missing_combinations",
    "contrasts",
    "evidence",
)
CAPABILITIES = {
    "scrna_population_cell_counts": {
        "required": list(_FIELDS),
        "optional": [],
        "description": (
            "Observed cells per declared biological unit and supplied population, with "
            "recorded collection stages; absent profiles and missing counts remain "
            "unavailable."
        ),
    },
    "scrna_population_contrast_support": {
        "required": list(_FIELDS),
        "optional": [],
        "description": (
            "Saved stage-specific contrast support and paired supplied-population "
            "membership per declared biological unit; no effect estimates or "
            "authenticated replication claim."
        ),
    },
    "milo_beeswarm": {
        "required": ["neighborhoods", "spatial_fdr_alpha"],
        "optional": ["biological_unit_count", "n_cells", "contrast_label", "source_label"],
        "description": (
            "Milo neighborhood log2 fold-change beeswarm grouped by cell type and "
            "SpatialFDR significance with explicit neighborhood/cell custody."
        ),
    },
    "milo_neighborhood_graph": {
        "required": ["neighborhoods", "edges", "embedding_name"],
        "optional": ["spatial_fdr_alpha", "biological_unit_count", "n_cells", "source_label"],
        "description": (
            "Milo k-NN neighborhood graph in equal-aspect embedding coordinates with "
            "neighborhood size and zero-centered log2 fold-change fill."
        ),
    },
    "sccoda_effects": {
        "required": ["effects", "reference_cell_type", "covariate"],
        "optional": ["biological_unit_count", "credible_level", "source_label"],
        "description": (
            "scCODA compositional log-fold effects with credible intervals anchored to "
            "the declared reference cell type."
        ),
    },
    "deconvolution_diagnostics": {
        "required": ["proportions", "method", "denominator_kind"],
        "optional": [
            "benchmark_truth",
            "loco_redistribution",
            "cell_size_factors",
            "residuals",
            "biological_unit_count",
            "source_label",
        ],
        "description": (
            "Reference-based bulk deconvolution sample proportions with optional "
            "benchmark truth, LOCO redistribution matrix, and cell-size factor S_c diagnostics."
        ),
    },
}
LIMITATIONS = [
    "Pre-fit counts and membership only; no fitted effects or significance tests.",
    (
        "Embryo identities and stages are declared; independence is not authenticated, "
        "and cells are not biological replicates."
    ),
    "Missing population profiles or counts are unavailable, never zero-filled.",
]
DISPLAY_ORDER = "Declared stage order; original unit order within each stage."


def _text(value, label):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 200
        or "\x00" in value
    ):
        raise ValueError("scrna_plot_requires_bounded_" + label)
    return value


def _texts(value, label, maximum):
    require_unique(value, label)
    if not 1 <= len(value) <= maximum:
        raise ValueError("scrna_plot_category_budget_exceeded:" + label)
    return [_text(item, label) for item in value]


def _integer(value, label, *, minimum=0):
    if type(value) is not int or not minimum <= value <= 2**53 - 1:
        raise ValueError("scrna_plot_requires_saved_integer:" + label)
    return value


def _sha(value, label):
    if not isinstance(value, str) or re.fullmatch("[a-f0-9]{64}", value) is None:
        raise ValueError("scrna_plot_requires_source_digest:" + label)
    return value


def _records(value, label, maximum, *, empty=False):
    if not isinstance(value, list) or not (0 if empty else 1) <= len(value) <= maximum:
        raise ValueError("scrna_plot_row_budget_exceeded:" + label)
    return value


def _validate_global_design(global_design):
    if global_design is not None:
        require_fields(
            global_design, ("identifiable", "refusal_codes", "diagnostics", "warnings")
        )
        if (
            global_design["identifiable"] is not None
            and type(global_design["identifiable"]) is not bool
        ):
            raise ValueError("scrna_plot_global_design_status_invalid")
        for code in _records(
            global_design["refusal_codes"], "design_refusal_codes", 64, empty=True
        ):
            _text(code, "design_refusal_code")
        if not isinstance(global_design["diagnostics"], dict):
            raise ValueError("scrna_plot_global_design_diagnostics_invalid")
        for warning in _records(
            global_design["warnings"], "design_warnings", 128, empty=True
        ):
            if not isinstance(warning, dict):
                raise ValueError("scrna_plot_global_design_warning_invalid")
            _text(warning.get("code"), "design_warning_code")


def _validate_plot_evidence(evidence):
    require_fields(
        evidence,
        (
            "source_sha256",
            "specification_sha256",
            "design_sha256",
            "result_format",
            "result_status",
            "source_kind",
            "biological_unit_identity_status",
            "independence_verified",
        ),
        ("source_limitations", "global_design"),
    )
    source_limits = _records(
        evidence.get("source_limitations", []), "source_limitations", 128, empty=True
    )
    if any(
        not isinstance(note, str)
        or not note.strip()
        or len(note) > 4000
        or "\x00" in note
        for note in source_limits
    ):
        raise ValueError("scrna_plot_source_limitations_invalid")
    _validate_global_design(evidence.get("global_design"))
    for name in ("source_sha256", "specification_sha256", "design_sha256"):
        _sha(evidence[name], name)
    if (
        evidence["source_kind"] != "pre_fit"
        or evidence["biological_unit_identity_status"] != "declared"
        or evidence["independence_verified"] is not False
        or evidence["result_format"]
        not in (FORMATS | _CONTRAST_RESULT_FORMATS)
        - {"devbench.scrna-population-audit/1", "devbench.scrna-population-summary/1"}
        or evidence["result_status"]
        not in {"completed", "scientific_refusal", "scientific_failure"}
    ):
        raise ValueError("scrna_plot_evidence_scope_invalid")


def _plot_membership(data, populations, stages, units):
    profiles = _records(data["profiles"], "profiles", 256)
    missing = _records(
        data["missing_combinations"], "missing_combinations", 512, empty=True
    )
    identities, membership, stages_by_unit = [], {}, {}
    for item in [*profiles, *missing]:
        observed = "profile_id" in item
        require_fields(
            item,
            ("profile_id", "biological_unit", "population", "stage", "cell_count")
            if observed
            else ("biological_unit", "population", "stage"),
        )
        unit, population, stage = (
            item[key] for key in ("biological_unit", "population", "stage")
        )
        if unit not in units or population not in populations or stage not in stages:
            raise ValueError("scrna_plot_profile_outside_declared_membership")
        if unit in stages_by_unit and stages_by_unit[unit] != stage:
            raise ValueError("scrna_plot_biological_unit_crosses_collection_stages")
        stages_by_unit[unit] = stage
        key = (unit, population)
        if key in membership:
            raise ValueError("scrna_plot_duplicate_population_profile")
        membership[key] = item if observed else None
        if observed:
            identities.append(_text(item["profile_id"], "profile_id"))
            if item["cell_count"] is not None:
                _integer(item["cell_count"], "cell_count", minimum=1)
    require_unique(identities, "population_profile_ids")
    if set(membership) != {
        (unit, population) for unit in units for population in populations
    }:
        raise ValueError("scrna_plot_missing_combinations_must_be_explicit")
    return membership, stages_by_unit


def _validate_saved_contrasts(
    data, populations, stages, units, membership, stages_by_unit
):
    contrasts = _records(data["contrasts"], "contrasts", 20)
    require_unique([item["contrast_id"] for item in contrasts], "contrast_ids")
    if [item["stage"] for item in contrasts] != stages:
        raise ValueError("scrna_plot_contrast_stage_order_mismatch")
    for contrast in contrasts:
        require_fields(
            contrast,
            (
                "contrast_id",
                "stage",
                "numerator",
                "denominator",
                "paired_unit_count",
                "minimum_paired_units",
                "estimable",
                "supported",
                "refusal_code",
            ),
            ("vector",),
        )
        _text(contrast["contrast_id"], "contrast_id")
        if [contrast["denominator"], contrast["numerator"]] != populations:
            raise ValueError("scrna_plot_contrast_population_mismatch")
        paired = sum(
            all(
                membership[(unit, population)] is not None for population in populations
            )
            for unit in units
            if stages_by_unit[unit] == contrast["stage"]
        )
        if _integer(contrast["paired_unit_count"], "paired_unit_count") != paired:
            raise ValueError("scrna_plot_paired_unit_count_mismatch")
        minimum = _integer(
            contrast["minimum_paired_units"], "minimum_paired_units", minimum=1
        )
        if (
            type(contrast["estimable"]) is not bool
            or type(contrast["supported"]) is not bool
            or contrast["supported"] != (contrast["estimable"] and paired >= minimum)
        ):
            raise ValueError("scrna_plot_saved_contrast_support_inconsistent")
        if contrast["refusal_code"] is not None:
            _text(contrast["refusal_code"], "refusal_code")


def _saved_summary_axes(document, design):
    if document.get("result_format") not in _CONTRAST_RESULT_FORMATS:
        raise ValueError("scrna_plot_summary_result_format_invalid")
    require_fields(document["result_artifact"], ("sha256", "size_bytes"))
    _sha(document["result_artifact"]["sha256"], "result_artifact")
    _integer(
        document["result_artifact"]["size_bytes"],
        "result_artifact_bytes",
        minimum=1,
    )
    populations = [
        design["contrasts"][0]["denominator"],
        design["contrasts"][0]["numerator"],
    ]
    stages = [item["stage"] for item in design["contrasts"]]
    return populations, stages


def _saved_specification_axes(document, design):
    specification = validate_population_spec(document["specification"])
    if (
        content_sha256(specification) != document["specification_sha256"]
        or specification["source_sha256"] != document["source_sha256"]
        or specification["biological_unit_column"] != design["biological_unit_column"]
    ):
        raise ValueError("scrna_plot_specification_binding_mismatch")
    if (
        content_sha256(
            {key: value for key, value in design.items() if key != "design_sha256"}
        )
        != design["design_sha256"]
    ):
        raise ValueError("scrna_plot_saved_design_digest_mismatch")
    populations = [item["label"] for item in specification["populations"]]
    stages = specification["stage_levels"]
    return populations, stages


def _validate(data):
    require_fields(data, _FIELDS)
    if len(json.dumps(data, allow_nan=False).encode()) > 512_000:
        raise ValueError("scrna_plot_metadata_byte_budget_exceeded")
    populations = _texts(data["populations"], "populations", 2)
    if len(populations) != 2:
        raise ValueError("scrna_plot_requires_two_supplied_populations")
    stages = _texts(data["stages"], "stages", 20)
    units = _texts(data["biological_unit_levels"], "biological_units", 256)
    _text(data["biological_unit_column"], "biological_unit_column")
    _validate_plot_evidence(data["evidence"])
    membership, stages_by_unit = _plot_membership(data, populations, stages, units)
    _validate_saved_contrasts(
        data, populations, stages, units, membership, stages_by_unit
    )
    return membership, stages_by_unit


def saved_population_plot_input(document):
    """Project only retained profile counts and contrast-support metadata."""
    from .scientific_plot_sources import MissingSavedPlotInputs

    if document.get("format") not in FORMATS:
        raise ValueError("scrna_plot_result_format_unsupported")
    design, audit = document.get("design"), document.get("audit")
    if (
        document["format"] == "devbench.scrna-population-audit/1"
        or not isinstance(design, dict)
        or not design.get("profiles")
        or not design.get("contrasts")
    ):
        raise MissingSavedPlotInputs(
            "scrna_saved_embryo_population_profiles_and_contrast_support_absent"
        )
    if not isinstance(audit, dict):
        raise ValueError("scrna_plot_saved_audit_required")
    summary = document["format"] == "devbench.scrna-population-summary/1"
    axes = _saved_summary_axes if summary else _saved_specification_axes
    populations, stages = axes(document, design)
    data = {
        name: deepcopy(design[name])
        for name in (
            "biological_unit_column",
            "biological_unit_levels",
            "profiles",
            "missing_combinations",
            "contrasts",
        )
    }
    for profile in data["profiles"]:
        profile.setdefault("cell_count", None)
    data.update(
        populations=populations,
        stages=stages,
        evidence={
            "source_sha256": document["source_sha256"],
            "specification_sha256": document["specification_sha256"],
            "design_sha256": design["design_sha256"],
            "result_format": document.get("result_format", document["format"]),
            "result_status": document["status"],
            "source_kind": "pre_fit",
            "biological_unit_identity_status": audit.get(
                "biological_unit_identity_status"
            ),
            "independence_verified": audit.get("independence_verified"),
            "source_limitations": deepcopy(document.get("limitations", [])),
            "global_design": {
                "identifiable": design.get("identifiable"),
                "refusal_codes": deepcopy(design.get("refusal_codes", [])),
                "diagnostics": deepcopy(design.get("diagnostics", {})),
                "warnings": deepcopy(design.get("warnings", [])),
            },
        },
    )
    _validate(data)
    if _integer(
        audit["declared_biological_unit_count"], "declared_biological_unit_count"
    ) != len(data["biological_unit_levels"]):
        raise ValueError("scrna_plot_declared_unit_count_mismatch")
    if set(audit["population_cell_counts"]) != set(populations):
        raise ValueError("scrna_plot_audit_population_membership_mismatch")
    for population in populations:
        count = _integer(
            audit["population_cell_counts"][population], "population_cell_count"
        )
        profiles = [
            item for item in data["profiles"] if item["population"] == population
        ]
        known_count = sum(
            item["cell_count"] for item in profiles if item["cell_count"] is not None
        )
        if known_count > count or (
            all(item["cell_count"] is not None for item in profiles)
            and count != known_count
        ):
            raise ValueError("scrna_plot_audit_population_count_mismatch")
    if _integer(audit["selected_cell_count"], "selected_cell_count") != sum(
        audit["population_cell_counts"].values()
    ):
        raise ValueError("scrna_plot_audit_selected_count_mismatch")
    return {
        "format": "devbench.scientific-plot-input/1",
        "title": "Saved supplied-population pre-fit diagnostics",
        "plots": [
            {"id": name, "capability": name, "data": deepcopy(data)}
            for name in ("scrna_population_cell_counts", "scrna_population_contrast_support")
        ],
        "limitations": [],
    }


def _design_context(data):
    """Keep global admission separate from local saved pairing/estimability."""
    evidence = data["evidence"]
    global_design = evidence.get("global_design") or {}
    refusals = global_design.get("refusal_codes", [])
    notes, warnings, qualifier = [], [], None
    if global_design.get("identifiable") is False or refusals:
        qualifier = "design refused"
        notes.append(
            "Global design refused: "
            + (
                "; ".join(refusals)
                or "saved design/result refusal; detailed reason unavailable"
            )
            + "."
        )
        warnings.extend(refusals or ["global_design_refused"])
    elif evidence["result_status"] == "scientific_refusal":
        qualifier = "result refused"
        notes.append(
            "Saved result status: scientific_refusal; this does not change the "
            "saved global design admission."
        )
        warnings.append("scientific_refusal")
        stage_reasons = [
            item["stage"] + ": " + item["refusal_code"]
            for item in data["contrasts"]
            if item["refusal_code"]
        ]
        if stage_reasons:
            notes.append(
                "Saved stage refusal reasons: " + "; ".join(stage_reasons) + "."
            )
    elif evidence["result_status"] == "scientific_failure":
        qualifier = "result failed"
        notes.append(
            "Saved result status: scientific_failure; descriptive metadata does "
            "not establish contrast admission."
        )
        warnings.append("scientific_failure")
    elif global_design.get("identifiable") is not True:
        qualifier = "admission unknown"
        notes.append("Global design admission was not retained.")
        warnings.append("global_design_admission_unavailable")
    if qualifier:
        notes.append(
            "Local paired population presence and saved stage estimability do not "
            "establish contrast admission."
        )
    diagnostic_codes = list(
        dict.fromkeys(warning["code"] for warning in global_design.get("warnings", []))
    )
    if diagnostic_codes:
        notes.append(
            "Saved global design warnings: "
            + "; ".join(diagnostic_codes)
            + ". Details remain in the inspector."
        )
        warnings.extend("global_design_warning:" + code for code in diagnostic_codes)
    return qualifier, notes, warnings


def build_panels(capability, data):
    if capability not in CAPABILITIES:
        raise ValueError("scrna_plot_capability_unsupported")
    if capability == "milo_beeswarm":
        return _milo_beeswarm(capability, deepcopy(data))
    if capability == "milo_neighborhood_graph":
        return _milo_neighborhood_graph(capability, deepcopy(data))
    if capability == "sccoda_effects":
        return _sccoda_effects(capability, deepcopy(data))
    if capability == "deconvolution_diagnostics":
        return _deconvolution_diagnostics(capability, deepcopy(data))
    membership, stages_by_unit = _validate(data)
    units, populations, stages = (
        data[name] for name in ("biological_unit_levels", "populations", "stages")
    )
    units = sorted(units, key=lambda unit: stages.index(stages_by_unit[unit]))
    qualifier, annotations, warnings = _design_context(data)
    title_suffix = " · " + qualifier if qualifier else ""
    rows, marks = [], []
    if capability == "scrna_population_cell_counts":
        for item in [*data["profiles"], *data["missing_combinations"]]:
            unit, population, stage = (
                item[name] for name in ("biological_unit", "population", "stage")
            )
            count = item.get("cell_count")
            identity = item.get(
                "profile_id",
                "missing:"
                + str(units.index(unit))
                + ":"
                + str(populations.index(population)),
            )
            x = units.index(unit) + (populations.index(population) - 0.5) * 0.36
            entry = row(
                identity,
                x,
                count,
                entity_kind="declared_population_profile",
                group=population,
                reason=(
                    "Saved population profile absent; cell count unavailable."
                    if "profile_id" not in item
                    else "Saved cell count unavailable."
                )
                if count is None
                else None,
                details={
                    **deepcopy(item),
                    "cell_count": count,
                    "evidence": data["evidence"],
                    "display_order": DISPLAY_ORDER,
                },
                warnings=warnings,
            )
            rows.append(entry)
            if count is not None:
                marks.append(
                    {
                        "type": "rect",
                        "keys": [entry["key"]],
                        "group": population,
                        "x": x - 0.16,
                        "y": 0.0,
                        "width": 0.32,
                        "height": float(count),
                    }
                )
        return [
            panel(
                capability,
                "Observed cells by declared embryo and population" + title_suffix,
                rows,
                marks=marks,
                x_categories=[
                    unit
                    if re.search(
                        r"(?<![A-Za-z0-9])"
                        + re.escape(stages_by_unit[unit])
                        + r"(?![A-Za-z0-9])",
                        unit,
                    )
                    else unit + "\n" + stages_by_unit[unit]
                    for unit in units
                ],
                axes={
                    "x": {
                        "label": "Embryo and stage",
                        "unit": "declared labels",
                        "transform": "identity",
                    },
                    "y": {
                        "label": "Observed count",
                        "unit": "cells",
                        "transform": "identity",
                    },
                },
                annotations=annotations,
                limitations=LIMITATIONS,
                epistemic_status="descriptive",
                evidence_level="L1",
                biological_unit_count=len(units),
                observation_count=len(rows),
                n_failed=sum(1 for r in rows if r["status"] == "excluded"),
                clinical_release_allowed=False,
            )
        ]
    contrasts = {item["stage"]: item for item in data["contrasts"]}
    for index, unit in enumerate(units):
        stage = stages_by_unit[unit]
        present = [
            population
            for population in populations
            if membership[(unit, population)] is not None
        ]
        paired = len(present) == len(populations)
        group = (
            "Both supplied populations recorded"
            if paired
            else "Population profile absent"
        )
        entry = row(
            unit,
            stages.index(stage),
            index,
            entity_kind="declared_biological_unit",
            group=group,
            details={
                "biological_unit": unit,
                "stage": stage,
                "populations_present": present,
                "populations_absent": [
                    population
                    for population in populations
                    if population not in present
                ],
                "paired_declared_unit": paired,
                "contrast": contrasts[stage],
                "evidence": data["evidence"],
                "display_order": DISPLAY_ORDER,
            },
            warnings=warnings,
        )
        rows.append(entry)
        marks.append(
            {
                "type": "point",
                "keys": [entry["key"]],
                "group": group,
                "x": entry["x"],
                "y": entry["y"],
                "radius": 6.0,
                "shape": "square" if paired else "triangle",
            }
        )
    stage_labels = [
        stage
        + "\n"
        + str(contrasts[stage]["paired_unit_count"])
        + " paired; "
        + (
            qualifier
            if qualifier and qualifier != "result refused"
            else "local criteria met"
            if contrasts[stage]["supported"]
            else "local criteria unmet"
        )
        for stage in stages
    ]
    return [
        panel(
            capability,
            "Saved population-contrast support" + title_suffix,
            rows,
            marks=marks,
            x_categories=stage_labels,
            y_categories=units,
            axes={
                "x": {
                    "label": "Collection stage",
                    "unit": "declared labels",
                    "transform": "identity",
                },
                "y": {
                    "label": "Declared embryo",
                    "unit": "identifier",
                    "transform": "identity",
                },
            },
            annotations=annotations,
            limitations=LIMITATIONS,
            epistemic_status="descriptive",
            evidence_level="L1",
            biological_unit_count=len(units),
            observation_count=len(rows),
            n_failed=sum(1 for r in rows if r["status"] == "excluded"),
            clinical_release_allowed=False,
        )
    ]


def _pop_status(record):
    status = record.get("status", "recorded")
    if status not in {"recorded", "failed", "missing", "excluded", "unavailable"}:
        raise ValueError("scrna_plot_unknown_record_status")
    if status != "recorded":
        return _text(record.get("reason"), "failure_reason")
    return None


def _source_label_limits(data, base_limits):
    limits = list(base_limits)
    if "source_label" in data:
        limits.append(
            f"Supplied source label: {_text(data['source_label'], 'source_label')}; this is not independent scientific validation."
        )
    return limits


def _milo_beeswarm(capability, data):
    spec = CAPABILITIES[capability]
    require_fields(data, spec["required"], spec["optional"])
    alpha = finite_number(data["spatial_fdr_alpha"])
    if not 0.0 < alpha <= 1.0:
        raise ValueError("milo_spatial_fdr_alpha_invalid")
    neighborhoods = _records(data["neighborhoods"], "neighborhoods", 20_000)
    require_unique([n["id"] for n in neighborhoods], "milo_neighborhood_ids")
    bio_units = (
        _integer(data["biological_unit_count"], "biological_unit_count")
        if data.get("biological_unit_count") is not None
        else 0
    )
    n_cells = (
        _integer(data["n_cells"], "n_cells")
        if data.get("n_cells") is not None
        else None
    )
    cell_types = []
    for n in neighborhoods:
        require_fields(
            n,
            ("id", "cell_type", "log2fc", "spatial_fdr"),
            ("n_cells", "status", "reason", "warnings"),
        )
        _text(n["id"], "neighborhood_id")
        ct = _text(n["cell_type"], "cell_type")
        if ct not in cell_types:
            cell_types.append(ct)
        finite_number(n["log2fc"], allow_none=True)
        fdr = finite_number(n["spatial_fdr"], allow_none=True)
        if fdr is not None and not 0.0 <= fdr <= 1.0:
            raise ValueError("milo_spatial_fdr_out_of_range")
        if "n_cells" in n and n["n_cells"] is not None:
            _integer(n["n_cells"], "neighborhood_n_cells")

    # Deterministic vertical beeswarm jitter around y = cell_type index
    rows = []
    valid_items = []
    for n in neighborhoods:
        reason = _pop_status(n)
        lfc = None if reason else finite_number(n["log2fc"], allow_none=True)
        fdr = None if reason else finite_number(n["spatial_fdr"], allow_none=True)
        if reason is None and (lfc is None or fdr is None):
            reason = n.get("reason") or "saved_milo_estimate_missing"
        y_idx = float(cell_types.index(n["cell_type"]))
        if reason is not None:
            group = "Unavailable"
        elif fdr <= alpha and lfc > 0:
            group = f"Enriched (SpatialFDR <= {alpha:g})"
        elif fdr <= alpha and lfc < 0:
            group = f"Depleted (SpatialFDR <= {alpha:g})"
        else:
            group = f"Not significant (SpatialFDR > {alpha:g})"
        r = row(
            n["id"],
            lfc if reason is None else None,
            y_idx if reason is None else None,
            entity_kind="neighborhood",
            key=f"milo:{n['id']}",
            group=group,
            reason=reason,
            warnings=n.get("warnings", []),
            details={**deepcopy(n), "spatial_fdr_alpha": alpha},
        )
        rows.append(r)
        if reason is None:
            valid_items.append((r, lfc, fdr, y_idx))

    marks = []
    if valid_items:
        x_vals = [item[1] for item in valid_items]
        span = max(x_vals) - min(x_vals) or 1.0
        bw = span / 24.0
        buckets = {}
        for r, lfc, fdr, y_idx in sorted(valid_items, key=lambda t: (t[3], t[1], t[0]["id"])):
            b = int(math.floor(lfc / bw))
            buckets.setdefault((y_idx, b), []).append((r, lfc, fdr, y_idx))
        max_offset = 0.34
        for (y_idx, _b), bucket in buckets.items():
            step = min(0.075, (2.0 * max_offset) / max(1, len(bucket)))
            for pos, (r, lfc, fdr, _y) in enumerate(bucket):
                rank = (pos + 1) // 2 * (1 if pos % 2 == 1 else -1) if pos > 0 else 0
                dy = max(-max_offset, min(max_offset, rank * step))
                if fdr <= alpha:
                    color = OKABE_ITO[5] if lfc > 0 else (OKABE_ITO[0] if lfc < 0 else NEUTRAL_SLATE)
                    shape = "circle"
                else:
                    color = OTHER_COLOR
                    shape = "circle"
                marks.append({
                    "type": "point",
                    "keys": [r["key"]],
                    "group": r["group"],
                    "x": lfc,
                    "y": y_idx + dy,
                    "radius": 3.5,
                    "shape": shape,
                    "style": {"fill": color, "stroke": color, "opacity": 0.85},
                })

    n_sig = sum(1 for _r, _l, fdr, _y in valid_items if fdr <= alpha)
    annotations = [
        f"Neighborhoods: {len(neighborhoods)} total ({len(valid_items)} finite, {n_sig} with SpatialFDR <= {alpha:g}).",
        "Deterministic vertical beeswarm offset per cell type; horizontal position is exact saved neighborhood log2FC.",
    ]
    if data.get("contrast_label"):
        annotations.append(f"Contrast: {_text(data['contrast_label'], 'contrast_label')}.")
    if n_cells is not None:
        annotations.append(f"Total cells across neighborhoods: {n_cells}; cells are not independent replicates.")
    return [
        panel(
            capability,
            "Milo neighborhood differential abundance beeswarm",
            rows,
            panel_id=f"{capability}:da",
            marks=marks,
            y_categories=cell_types,
            axes={
                "x": {"label": "Neighborhood log2 fold change", "unit": "log2_fold_change", "transform": "identity"},
                "y": {"label": "Cell type", "unit": "cell_type", "transform": "categorical"},
            },
            reference_lines=[{"axis": "x", "value": 0.0, "label": "Null log2FC = 0"}],
            annotations=annotations,
            limitations=_source_label_limits(
                data,
                [
                    "Overlapping k-NN neighborhoods are not independent tests; SpatialFDR controls graph-aware FDR.",
                    "Biological replication is determined by independent biological units (donors), not neighborhood or cell count.",
                ],
            ),
            epistemic_status="confirmatory" if bio_units > 0 else "descriptive",
            evidence_level="L2" if bio_units > 0 else "L1",
            biological_unit_count=bio_units,
            observation_count=n_cells if n_cells is not None else len(neighborhoods),
            tested_universe_size=len(neighborhoods),
            n_failed=sum(1 for r in rows if r["status"] == "excluded"),
            clinical_release_allowed=False,
        )
    ]


def _milo_neighborhood_graph(capability, data):
    spec = CAPABILITIES[capability]
    require_fields(data, spec["required"], spec["optional"])
    emb_name = _text(data["embedding_name"], "embedding_name")
    alpha = finite_number(data.get("spatial_fdr_alpha", 0.1))
    if not 0.0 < alpha <= 1.0:
        raise ValueError("milo_spatial_fdr_alpha_invalid")
    neighborhoods = _records(data["neighborhoods"], "neighborhoods", 20_000)
    edges = _records(data["edges"], "edges", 100_000, empty=True)
    require_unique([n["id"] for n in neighborhoods], "milo_graph_node_ids")
    require_unique([e["id"] for e in edges], "milo_graph_edge_ids")
    bio_units = (
        _integer(data["biological_unit_count"], "biological_unit_count")
        if data.get("biological_unit_count") is not None
        else 0
    )
    n_cells = (
        _integer(data["n_cells"], "n_cells")
        if data.get("n_cells") is not None
        else None
    )

    rows = []
    node_lookup = {}
    sig_lfcs = []
    sizes = []
    for n in neighborhoods:
        require_fields(
            n,
            ("id", "x", "y", "size", "log2fc", "spatial_fdr"),
            ("cell_type", "status", "reason", "warnings"),
        )
        _text(n["id"], "neighborhood_id")
        reason = _pop_status(n)
        x = None if reason else finite_number(n["x"], allow_none=True)
        y = None if reason else finite_number(n["y"], allow_none=True)
        size = None if reason else finite_number(n["size"], allow_none=True)
        lfc = None if reason else finite_number(n["log2fc"], allow_none=True)
        fdr = None if reason else finite_number(n["spatial_fdr"], allow_none=True)
        if reason is None and None in (x, y, size, lfc, fdr):
            reason = n.get("reason") or "saved_milo_graph_node_missing"
        if size is not None and size <= 0:
            raise ValueError("milo_neighborhood_size_must_be_positive")
        if fdr is not None and not 0.0 <= fdr <= 1.0:
            raise ValueError("milo_spatial_fdr_out_of_range")
        is_sig = reason is None and fdr <= alpha
        if reason is None:
            sizes.append(size)
            if is_sig:
                sig_lfcs.append(lfc)
        r = row(
            n["id"],
            x if reason is None else None,
            y if reason is None else None,
            entity_kind="neighborhood",
            key=f"nhood:{n['id']}",
            group=n.get("cell_type") or ("Significant" if is_sig else "Non-significant"),
            reason=reason,
            warnings=n.get("warnings", []),
            details={**deepcopy(n), "spatial_fdr_alpha": alpha, "is_significant": is_sig},
        )
        rows.append(r)
        node_lookup[n["id"]] = (r, size, lfc, is_sig)

    edge_rows = []
    valid_edges = []
    max_overlap = 1.0
    for e in edges:
        require_fields(e, ("id", "source", "target", "overlap_cells"), ("status", "reason", "warnings"))
        if e["source"] not in node_lookup or e["target"] not in node_lookup:
            raise ValueError("milo_graph_edge_endpoint_missing")
        reason = _pop_status(e)
        overlap = None if reason else finite_number(e["overlap_cells"], allow_none=True)
        if overlap is not None and overlap < 0:
            raise ValueError("milo_edge_overlap_must_be_nonnegative")
        src_row = node_lookup[e["source"]][0]
        tgt_row = node_lookup[e["target"]][0]
        if reason is None and (src_row["status"] != "recorded" or tgt_row["status"] != "recorded" or overlap is None):
            reason = e.get("reason") or "milo_edge_endpoint_or_overlap_unavailable"
        mx = None if reason else 0.5 * (src_row["x"] + tgt_row["x"])
        my = None if reason else 0.5 * (src_row["y"] + tgt_row["y"])
        er = row(
            e["id"],
            mx,
            my,
            entity_kind="edge",
            key=f"nhood_edge:{e['id']}",
            group="Neighborhood overlap",
            reason=reason,
            warnings=e.get("warnings", []),
            details=deepcopy(e),
        )
        edge_rows.append(er)
        if reason is None:
            max_overlap = max(max_overlap, overlap)
            valid_edges.append((er, src_row, tgt_row, overlap))

    all_rows = rows + edge_rows
    marks = []
    for er, src_row, tgt_row, overlap in valid_edges:
        marks.append({
            "type": "line",
            "keys": [er["key"], src_row["key"], tgt_row["key"]],
            "group": "Neighborhood overlap",
            "x1": src_row["x"],
            "y1": src_row["y"],
            "x2": tgt_row["x"],
            "y2": tgt_row["y"],
            "style": {
                "stroke": NEUTRAL_LIGHT,
                "stroke_width": 0.6 + 2.4 * (overlap / max_overlap),
                "opacity": 0.75,
            },
        })

    bounds = diverging_bounds(sig_lfcs if sig_lfcs else [0.0])
    max_size = max(sizes, default=1.0)
    max_radius = 12.0
    for r, size, lfc, is_sig in node_lookup.values():
        if r["status"] != "recorded":
            continue
        radius = max(3.0, max_radius * math.sqrt(size / max_size))
        mark = {
            "type": "point",
            "keys": [r["key"]],
            "group": r["group"],
            "x": r["x"],
            "y": r["y"],
            "radius": radius,
            "size_value": size,
            "shape": "circle",
        }
        if is_sig:
            mark["value"] = lfc
        else:
            mark["style"] = {"fill": OTHER_COLOR, "stroke": NEUTRAL_SLATE, "stroke_width": 0.8, "opacity": 0.75}
        marks.append(mark)

    return [
        panel(
            capability,
            f"Milo k-NN neighborhood graph ({emb_name})",
            all_rows,
            panel_id=f"{capability}:graph",
            marks=marks,
            axes={
                "x": {"label": f"{emb_name} 1", "unit": "embedding_coordinate", "transform": "identity"},
                "y": {"label": f"{emb_name} 2", "unit": "embedding_coordinate", "transform": "identity"},
            },
            color_scale={
                "label": f"Significant neighborhood log2FC (SpatialFDR <= {alpha:g})",
                "unit": "log2_fold_change",
                "palette": "RdBu_r",
                "domain": bounds["domain"],
                "center": 0,
            },
            size_scale={
                "label": "Neighborhood size",
                "unit": "cells",
                "domain": [0, max_size],
                "max_radius": max_radius,
            },
            annotations=[
                f"{len(neighborhoods)} neighborhoods, {len(valid_edges)} overlap edges; SpatialFDR <= {alpha:g} colored by zero-centered log2FC; non-significant shown in neutral gray.",
                "Equal embedding aspect ratio preserved; 2D coordinates represent the saved embedding layout only.",
            ],
            limitations=_source_label_limits(
                data,
                [
                    "Neighborhood graph layout reflects saved 2D embedding coordinates, not true biological distances.",
                    "Non-significant neighborhoods are shown in neutral gray rather than omitted.",
                ],
            ),
            epistemic_status="confirmatory" if bio_units > 0 else "descriptive",
            evidence_level="L2" if bio_units > 0 else "L1",
            biological_unit_count=bio_units,
            observation_count=n_cells if n_cells is not None else len(neighborhoods),
            tested_universe_size=len(neighborhoods),
            n_failed=sum(1 for r in all_rows if r["status"] == "excluded"),
            clinical_release_allowed=False,
        )
    ]


def _sccoda_effects(capability, data):
    spec = CAPABILITIES[capability]
    require_fields(data, spec["required"], spec["optional"])
    ref_ct = _text(data["reference_cell_type"], "reference_cell_type")
    covariate = _text(data["covariate"], "covariate")
    effects = _records(data["effects"], "effects", 512)
    require_unique([e["id"] for e in effects], "sccoda_effect_ids")
    require_unique([e["cell_type"] for e in effects], "sccoda_cell_types")
    bio_units = (
        _integer(data["biological_unit_count"], "biological_unit_count")
        if data.get("biological_unit_count") is not None
        else 0
    )
    credible_level = finite_number(data.get("credible_level", 0.95))
    if not 0.0 < credible_level < 1.0:
        raise ValueError("sccoda_credible_level_invalid")

    ordered = sorted(effects, key=lambda e: (e["cell_type"] != ref_ct, e["cell_type"]))
    cell_types = [e["cell_type"] for e in ordered]
    if ref_ct not in cell_types:
        ordered.insert(
            0,
            {
                "id": f"ref:{ref_ct}",
                "cell_type": ref_ct,
                "log_fold_change": 0.0,
                "ci_lower": 0.0,
                "ci_upper": 0.0,
                "is_credible": False,
            },
        )
        cell_types = [e["cell_type"] for e in ordered]

    rows, marks = [], []
    for idx, eff in enumerate(ordered):
        require_fields(
            eff,
            ("id", "cell_type", "log_fold_change", "ci_lower", "ci_upper"),
            ("inclusion_probability", "is_credible", "status", "reason", "warnings"),
        )
        reason = _pop_status(eff)
        is_ref = eff["cell_type"] == ref_ct
        est = None if reason else finite_number(eff["log_fold_change"], allow_none=True)
        lo = None if reason else finite_number(eff["ci_lower"], allow_none=True)
        hi = None if reason else finite_number(eff["ci_upper"], allow_none=True)
        if reason is None and None in (est, lo, hi):
            reason = eff.get("reason") or "saved_sccoda_effect_missing"
        if reason is None and is_ref and abs(est) > 1e-12:
            raise ValueError("sccoda_reference_cell_type_must_have_zero_log_fold_change")
        if reason is None and not (lo <= est <= hi):
            raise ValueError("sccoda_interval_must_contain_estimate")
        if eff.get("inclusion_probability") is not None:
            inc = finite_number(eff["inclusion_probability"])
            if not 0.0 <= inc <= 1.0:
                raise ValueError("sccoda_inclusion_probability_out_of_range")
        is_cred = bool(eff.get("is_credible", False if is_ref else (lo is not None and (lo > 0 or hi < 0))))
        if reason is not None:
            group = "Unavailable"
        elif is_ref:
            group = f"Reference cell type ({ref_ct})"
        elif is_cred and est > 0:
            group = "Credible increase"
        elif is_cred and est < 0:
            group = "Credible decrease"
        else:
            group = "Non-credible"
        r = row(
            eff["id"],
            est if reason is None else None,
            float(idx) if reason is None else None,
            entity_kind="cell_type",
            key=f"sccoda:{eff['cell_type']}",
            group=group,
            reason=reason,
            warnings=eff.get("warnings", []),
            link={"kind": "cell_type", "id": eff["cell_type"]},
            details={
                **deepcopy(eff),
                "reference_cell_type": ref_ct,
                "covariate": covariate,
                "credible_level": credible_level,
                "ci_lower": lo,
                "ci_upper": hi,
                "is_credible": is_cred,
            },
        )
        rows.append(r)
        if reason is None:
            if is_ref:
                marks.extend(
                    interval_marks(
                        est,
                        float(idx),
                        lo,
                        hi,
                        keys=[r["key"]],
                        group=group,
                        orientation="horizontal",
                        color=OKABE_ITO[7],
                        point_radius=5.5,
                        shape="diamond",
                    )
                )
            else:
                color = (
                    OKABE_ITO[5]
                    if (is_cred and est > 0)
                    else (OKABE_ITO[0] if (is_cred and est < 0) else OTHER_COLOR)
                )
                marks.extend(
                    interval_marks(
                        est,
                        float(idx),
                        lo,
                        hi,
                        keys=[r["key"]],
                        group=group,
                        orientation="horizontal",
                        color=color,
                        point_radius=4.5,
                        shape="circle",
                    )
                )

    return [
        panel(
            capability,
            f"scCODA compositional effects ({covariate}; ref={ref_ct})",
            rows,
            panel_id=f"{capability}:credible",
            marks=marks,
            y_categories=cell_types,
            axes={
                "x": {"label": "Compositional log-fold change", "unit": "log_fold_change", "transform": "identity"},
                "y": {"label": "Cell type", "unit": "cell_type", "transform": "categorical"},
            },
            reference_lines=[{"axis": "x", "value": 0.0, "label": f"Reference ({ref_ct}) = 0"}],
            annotations=[
                f"Covariate: {covariate}; reference cell type anchored at 0: {ref_ct}; {int(round(credible_level * 100))}% posterior credible intervals.",
                "Compositional log-fold effects are relative to the declared reference cell type, not absolute tissue abundances.",
            ],
            limitations=_source_label_limits(
                data,
                [
                    "scCODA estimates compositional shifts relative to the chosen reference cell type.",
                    "All tested cell types (credible and non-credible) are retained without truncation.",
                ],
            ),
            epistemic_status="confirmatory" if bio_units > 0 else "descriptive",
            evidence_level="L2" if bio_units > 0 else "L1",
            biological_unit_count=bio_units,
            observation_count=len(ordered),
            tested_universe_size=len(ordered),
            reference_group=ref_ct,
            n_failed=sum(1 for r in rows if r["status"] == "excluded"),
            clinical_release_allowed=False,
        )
    ]


def _deconvolution_diagnostics(capability, data):
    spec = CAPABILITIES[capability]
    require_fields(data, spec["required"], spec["optional"])
    method = _text(data["method"], "deconvolution_method")
    denom = _text(data["denominator_kind"], "denominator_kind")
    proportions = _records(data["proportions"], "proportions", 20_000)
    require_unique([p["id"] for p in proportions], "deconvolution_proportion_ids")

    sample_order = []
    sample_cond = {}
    sample_sums = {}
    raw_cell_types = []
    bio_units = set()
    for rec in proportions:
        require_fields(
            rec,
            ("id", "sample_id", "biological_unit_id", "condition", "cell_type", "proportion"),
            ("status", "reason", "warnings"),
        )
        sid = _text(rec["sample_id"], "sample_id")
        uid = _text(rec["biological_unit_id"], "biological_unit_id")
        cond = _text(rec["condition"], "condition")
        ct = _text(rec["cell_type"], "cell_type")
        bio_units.add(uid)
        if sid not in sample_cond:
            sample_cond[sid] = cond
            sample_order.append(sid)
        raw_cell_types.append(ct)
        reason = _pop_status(rec)
        if reason is None:
            prop = finite_number(rec["proportion"], allow_none=True)
            if prop is not None:
                if not 0.0 <= prop <= 1.0:
                    raise ValueError("deconvolution_proportion_out_of_range")
                sample_sums[sid] = sample_sums.get(sid, 0.0) + prop
    for sid, total in sample_sums.items():
        if total > 1.0 + 1e-6:
            raise ValueError(f"deconvolution_sample_proportions_exceed_one:{sid}")

    bio_unit_count = (
        _integer(data["biological_unit_count"], "biological_unit_count")
        if data.get("biological_unit_count") is not None
        else len(bio_units)
    )
    sample_order.sort(key=lambda s: (sample_cond[s], s))
    collapsed = collapse_categories(raw_cell_types, max_categories=8) if len(set(raw_cell_types)) > 8 else None
    color_map = collapsed["color_map"] if collapsed else {}
    mapped_lookup = (
        dict(zip(raw_cell_types, collapsed["mapped_values"], strict=True))
        if collapsed
        else {}
    )

    prop_rows, prop_marks, baselines = [], [], {sid: 0.0 for sid in sample_order}
    for rec in proportions:
        reason = _pop_status(rec)
        prop = None if reason else finite_number(rec["proportion"], allow_none=True)
        if reason is None and prop is None:
            reason = rec.get("reason") or "saved_deconvolution_proportion_missing"
        sid = rec["sample_id"]
        x_idx = sample_order.index(sid)
        group_name = mapped_lookup.get(rec["cell_type"], rec["cell_type"])
        base = baselines[sid]
        r = row(
            rec["id"],
            float(x_idx) if reason is None else None,
            (base + 0.5 * prop) if reason is None else None,
            entity_kind="sample",
            key=f"deconv:{rec['id']}",
            group=group_name,
            reason=reason,
            warnings=rec.get("warnings", []),
            link={"kind": "sample", "id": sid},
            details={**deepcopy(rec), "method": method, "denominator_kind": denom, "display_group": group_name},
        )
        prop_rows.append(r)
        if reason is None and prop > 0:
            mark = {
                "type": "rect",
                "keys": [r["key"]],
                "group": group_name,
                "x": x_idx - 0.35,
                "y": base,
                "width": 0.7,
                "height": prop,
            }
            if group_name in color_map:
                mark["style"] = {"fill": color_map[group_name]}
            prop_marks.append(mark)
            baselines[sid] = base + prop

    prop_notes = [
        f"Method: {method}; denominator: {denom}; {len(sample_order)} samples across {bio_unit_count} biological units.",
    ]
    if collapsed:
        prop_notes.append(f"Collapsed {collapsed['collapsed_count']} minor cell types into 'Other' (#9E9E9E) for legibility.")
    x_labels = [f"{sid}\n({sample_cond[sid]})" for sid in sample_order]
    base_limits = _source_label_limits(
        data,
        [
            "Reference-based deconvolution proportions depend on signature matrix completeness and cell-size assumptions.",
            "Estimated cell-type fractions do not establish causal abundance shifts without biological replication.",
        ],
    )
    panels_out = [
        panel(
            capability,
            f"Bulk deconvolution proportions ({method})",
            prop_rows,
            panel_id=f"{capability}:proportions",
            marks=prop_marks,
            x_categories=x_labels,
            axes={
                "x": {"label": "Sample (condition)", "unit": "sample", "transform": "categorical"},
                "y": {"label": "Estimated proportion", "unit": "fraction", "transform": "identity"},
            },
            annotations=prop_notes,
            limitations=base_limits,
            epistemic_status="descriptive",
            evidence_level="L1",
            biological_unit_count=bio_unit_count,
            observation_count=len(proportions),
            tested_universe_size=len(set(raw_cell_types)),
            n_failed=sum(1 for r in prop_rows if r["status"] == "excluded"),
            clinical_release_allowed=False,
        )
    ]

    if data.get("benchmark_truth") is not None:
        bench = _records(data["benchmark_truth"], "benchmark_truth", 10_000)
        require_unique([b["id"] for b in bench], "deconvolution_benchmark_ids")
        b_rows, b_marks, trues, ests = [], [], [], []
        for b in bench:
            require_fields(b, ("id", "cell_type", "sample_id", "true_proportion", "estimated_proportion"), ("status", "reason"))
            reason = _pop_status(b)
            tp = None if reason else finite_number(b["true_proportion"], allow_none=True)
            ep = None if reason else finite_number(b["estimated_proportion"], allow_none=True)
            if reason is None and None in (tp, ep):
                reason = b.get("reason") or "benchmark_proportion_missing"
            r = row(
                b["id"],
                tp if reason is None else None,
                ep if reason is None else None,
                entity_kind="sample",
                key=f"bench:{b['id']}",
                group=b["cell_type"],
                reason=reason,
                link={"kind": "sample", "id": b["sample_id"]},
                details=deepcopy(b),
            )
            b_rows.append(r)
            if reason is None:
                trues.append(tp)
                ests.append(ep)
                b_marks.append({
                    "type": "point",
                    "keys": [r["key"]],
                    "group": r["group"],
                    "x": tp,
                    "y": ep,
                    "radius": 4.0,
                    "shape": "circle",
                })
        b_notes = [f"Benchmark comparison across {len(trues)} valid (true, estimated) pairs."]
        if trues:
            rmse = math.sqrt(sum((e - t) ** 2 for t, e in zip(trues, ests)) / len(trues))
            b_notes.append(f"RMSE = {rmse:.4f}.")
            hi = max(1.0, max(trues), max(ests))
            b_marks.append({
                "type": "line",
                "keys": [r["key"] for r in b_rows if r["status"] == "recorded"],
                "group": "Identity y = x",
                "x1": 0.0,
                "y1": 0.0,
                "x2": hi,
                "y2": hi,
                "style": {"stroke": NEUTRAL_SLATE, "stroke_width": 1.2, "dash": [4, 3]},
            })
        panels_out.append(
            panel(
                capability,
                f"Deconvolution benchmark: true vs estimated ({method})",
                b_rows,
                panel_id=f"{capability}:benchmark",
                marks=b_marks,
                axes={
                    "x": {"label": "True mixture proportion", "unit": "fraction", "transform": "identity"},
                    "y": {"label": "Estimated proportion", "unit": "fraction", "transform": "identity"},
                },
                annotations=b_notes,
                limitations=base_limits,
                epistemic_status="descriptive",
                evidence_level="L2",
                biological_unit_count=bio_unit_count,
                observation_count=len(bench),
                n_failed=sum(1 for r in b_rows if r["status"] == "excluded"),
                clinical_release_allowed=False,
            )
        )

    if data.get("loco_redistribution") is not None:
        loco = data["loco_redistribution"]
        require_fields(loco, ("held_out_types", "target_types", "matrix"))
        held = list(loco["held_out_types"])
        targets = list(loco["target_types"])
        mat = matrix_panel(
            capability,
            f"Leave-one-cell-type-out (LOCO) redistribution ({method})",
            loco["matrix"],
            held,
            targets,
            unit="fraction",
            diverging=False,
            epistemic_status="descriptive",
            evidence_level="L2",
            biological_unit_count=bio_unit_count,
            observation_count=len(held) * len(targets),
            clinical_release_allowed=False,
        )
        mat["id"] = f"{capability}:loco"
        mat["axes"]["x"]["label"] = "Target cell type"
        mat["axes"]["y"]["label"] = "Held-out cell type"
        mat["limitations"] = [*mat["limitations"], *base_limits]
        panels_out.append(mat)

    if data.get("cell_size_factors") is not None:
        factors = _records(data["cell_size_factors"], "cell_size_factors", 512)
        require_unique([f["id"] for f in factors], "cell_size_factor_ids")
        cs_rows, cs_marks = [], []
        for idx, rec in enumerate(factors):
            require_fields(rec, ("id", "cell_type", "size_factor"), ("status", "reason"))
            reason = _pop_status(rec)
            sf = None if reason else finite_number(rec["size_factor"], allow_none=True)
            if reason is None and sf is None:
                reason = rec.get("reason") or "cell_size_factor_missing"
            if sf is not None and sf <= 0:
                raise ValueError("cell_size_factor_must_be_positive")
            r = row(
                rec["id"],
                sf if reason is None else None,
                float(idx) if reason is None else None,
                entity_kind="cell_type",
                key=f"cell_size:{rec['cell_type']}",
                group=rec["cell_type"],
                reason=reason,
                link={"kind": "cell_type", "id": rec["cell_type"]},
                details=deepcopy(rec),
            )
            cs_rows.append(r)
            if reason is None:
                cs_marks.append({
                    "type": "line",
                    "keys": [r["key"]],
                    "group": r["group"],
                    "x1": 0.0,
                    "y1": float(idx),
                    "x2": sf,
                    "y2": float(idx),
                    "style": {"stroke": OKABE_ITO[0], "stroke_width": 1.8},
                })
                cs_marks.append({
                    "type": "point",
                    "keys": [r["key"]],
                    "group": r["group"],
                    "x": sf,
                    "y": float(idx),
                    "radius": 4.5,
                    "shape": "circle",
                    "style": {"fill": OKABE_ITO[0], "stroke": OKABE_ITO[0]},
                })
        panels_out.append(
            panel(
                capability,
                f"Cell-size factor (S_c) diagnostics ({method})",
                cs_rows,
                panel_id=f"{capability}:cell_size",
                marks=cs_marks,
                y_categories=[rec["cell_type"] for rec in factors],
                axes={
                    "x": {"label": "Cell-size factor S_c", "unit": "relative_rna_content", "transform": "identity"},
                    "y": {"label": "Cell type", "unit": "cell_type", "transform": "categorical"},
                },
                reference_lines=[{"axis": "x", "value": 1.0, "label": "Unit scaling (S_c = 1)"}],
                annotations=[f"Cell-size scaling factors S_c supplied for {len(factors)} cell types."],
                limitations=base_limits,
                epistemic_status="descriptive",
                evidence_level="L1",
                biological_unit_count=bio_unit_count,
                observation_count=len(factors),
                n_failed=sum(1 for r in cs_rows if r["status"] == "excluded"),
                clinical_release_allowed=False,
            )
        )
    return panels_out
