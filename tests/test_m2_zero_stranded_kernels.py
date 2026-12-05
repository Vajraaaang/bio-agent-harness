"""Independent inventory of the P1 replacements in the M2 PR board."""

import pytest

from devbench.engine.mounted_worker_registry import BUILTIN_WORKERS
from devbench.mcp.registry import catalog
from rna_kernels.m2_contract import KERNEL_AXES
from rna_kernels.mounted_m2 import _adapter
from tests.test_m2_1_e2e import _brain, _plan
from tests.test_m2_4_e2e import binding, register_port
from tests.test_mcp_13_tool_control_plane import NAMES, _ok

pytest_plugins = ["tests.test_m2_1_e2e"]
pytestmark = pytest.mark.wal

# Maintained against the four milestone rows, independently of the registry:
# deleting a registration cannot redefine the expected solver population.
MOUNTED = {
    "A1": ("donor_forensics",),
    "A2": ("snrna_droplet_qc", "scrna_ambient_decontamination", "scrna_doublets"),
    "B1": ("scrna_pseudobulk_dreamlet", "scrna_nebula_glmm", "scrna_lemur_de"),
    "B2": (
        "scrna_nb_countsplit",
        "scrna_annotate_cells",
        "scrna_clusterde",
        "scrna_cadet",
    ),
    "B3": ("scrna_milo_da", "scrna_milode", "scrna_sccoda", "scrna_propeller"),
    "B5": ("rna_scenic_plus", "rna_decoupler_consensus"),
    "B6": (
        "fit_donor_trajectory",
        "scrna_cellrank2",
        "scrna_lamian",
        "scrna_condiments",
        "scrna_tradeseq",
        "scrna_palantir",
    ),
    "B7": ("scrna_integrate_qualified", "scrna_cross_species_integrate"),
    "B9": ("scrna_ccc_liana", "scrna_multinichenet"),
    "B10": ("scrna_sceptre", "scrna_mixscape", "scrna_cinema_ot"),
}
PATHWAYS = {
    "rna_pathway_camera",
    "network_regulon_enrichment",
    "network_motif_enrichment",
}


def test_inventory_resolves_every_solver_and_companion(plane):
    from jsonschema import Draft202012Validator

    from devbench.mcp.schemas import SUCCESS

    assert set(SUCCESS) == set(NAMES) and len(NAMES) == 13
    entries = {}
    sidecar_schemas = {}
    for names in (*MOUNTED.values(), sorted(PATHWAYS)):
        found = _ok(
            plane,
            "list_kernels_and_methods",
            {"include_parameter_schema": True, "kernel_ids": list(names)},
        )
        for row in found["kernels"]:
            entries[row["kernel_id"]] = row
            if "plot_sidecar_schema" in found:
                sidecar_schemas[row["kernel_id"]] = found["plot_sidecar_schema"]
    expected = {n: axis for axis, names in MOUNTED.items() for n in names}
    assert KERNEL_AXES == expected
    worker = BUILTIN_WORKERS.worker("rna_kernels.mounted_m2")
    for name, axis in (expected | dict.fromkeys(PATHWAYS, "B5")).items():
        row = entries[name]
        assert axis in row["capability_axes"] and row["lane"] == "tier1_curated"
        assert row["required_representations"] and row["parameter_schema"]
        sidecar_schema = row["plot_sidecar_schema"]
        if sidecar_schema == {"$ref": "#/plot_sidecar_schema"}:
            sidecar_schema = sidecar_schemas[name]
        assert (
            row["supports_plot_sidecar"]
            and "rows" in sidecar_schema["required"]
        )
        Draft202012Validator.check_schema(sidecar_schema)
        assert catalog()[name].images, name
        if name in expected:
            assert catalog()[name].images <= worker.image_ids
            assert _adapter(name).__module__.startswith("rna_kernels.")


def test_previous_waves_remain_plannable(plane):
    from tests.test_p3_scrna_composition import _input, _spec

    root = plane.input_root
    data = _brain()
    path = root / "brain.h5ad"
    data.write_h5ad(path)
    reg = register_port(plane, path, "count_1_raw_counts")
    counts = binding(reg["artifact"])

    def add(filename, content, rep):
        target = root / filename
        target.write_text(content)
        return binding(register_port(plane, target, rep, reg["session_id"])["artifact"])

    ref = add("ref.json", '{"purpose":"reference"}', "reference_only")
    labels = add("labels.json", '{"purpose":"labels"}', "metadata_only")
    reference = root / "reference.h5ad"
    data[:40].copy().write_h5ad(reference)
    annotation = binding(
        register_port(plane, reference, "reference_only", reg["session_id"])["artifact"]
    )
    comp = add("composition.json", _input().model_dump_json(), "derived_summary")
    special = {
        "scrna_annotate_cells": (
            {"method": "singler", "label_provenance": "frozen_external_reference"},
            {"reference": annotation},
        ),
        "scrna_integrate_qualified": (
            {},
            {"label_qualification": ref, "labels": labels},
        ),
        "scrna_cross_species_integrate": (
            {"regime": "close_mammals"},
            {"label_qualification": ref, "labels": labels, "homology": ref},
        ),
        "scrna_clusterde": ({"batch_key": "capture"}, {}),
        "scrna_cadet": (
            {"unit_key": "donor", "target_feature": "G1"},
            {"reference": ref},
        ),
        "scrna_nb_countsplit": ({}, {"split_dispersion": ref}),
    }
    for axis in ("A1", "A2", "B1", "B2", "B3", "B7"):
        for name in MOUNTED[axis]:
            params, extra = special.get(name, ({}, {}))
            inputs = {"expression": counts, **extra}
            if axis == "B1":
                params = {"numerator": "case", "denominator": "control"}
            elif name in {"scrna_milo_da", "scrna_milode"}:
                params = {"reference": "control", "test": "case"}
                inputs = {"embedding": counts}
                if name == "scrna_milode":
                    inputs["expression"] = counts
            elif name in {"scrna_sccoda", "scrna_propeller"}:
                params = (
                    _spec().model_dump(mode="json")
                    if name == "scrna_sccoda"
                    else {"baseline_condition": "control", "target_condition": "case"}
                )
                inputs = {"composition": comp}
            plan = dict(_plan(reg, name, params), input_bindings=inputs)
            assert _ok(plane, "freeze_analysis_plan", plan)["plan_sha256"]
