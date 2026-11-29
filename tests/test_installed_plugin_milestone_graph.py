"""Replay earlier milestone workers through the installed plugin and Studio."""

import pytest

from rna_kernels.m2_contract import WAVE4_AXES
from tests.test_installed_plugin_m4_extensions_graph import exercise_installed
from tests.test_research_daemon import _admission

pytestmark = pytest.mark.wal
WAVE4 = set(WAVE4_AXES) - {"rna_decoupler_consensus"}
BULK = {"bulk_deconvolution", "bulk_splicing", "bulk_dtu", "phenotype_prediction"}
QC = {
    "donor_forensics",
    "snrna_droplet_qc",
    "scrna_doublets",
    "scrna_ambient_decontamination",
}
MARKERS = {"scrna_clusterde", "scrna_cadet", "scrna_nb_countsplit"}
COMPOSITION = {"scrna_sccoda", "scrna_propeller"}
SPATIAL = {
    "spatial_svg",
    "spatial_tissue_graph",
    "spatial_banksy",
    "spatial_deconvolution",
    "spatial_giotto",
}


def declared(path, rep):
    body = _admission(path)
    body["representation_class"] = rep
    body["input"]["file_kind"] = {
        "reference_only": "reference",
        "metadata_only": "metadata",
        "derived_summary": "metadata",
    }.get(rep, "expression")
    if rep == "size_factor_normalized":
        body["provenance_declaration"]["count_provenance"] = "normalized expression"
    return body


def _spatial(inputs, name):
    import anndata
    import pandas as pd

    from devbench.core.spatial_reference_cohorts import (
        synthetic_mirror,
        synthetic_reference,
    )
    from tests.test_m4_2_spatial_e2e import SELECT, _store

    cohort = "kuppe_2022"
    data = synthetic_mirror(cohort)
    declarations = {"expression": _admission(_store(inputs, data))}
    params = dict(SELECT)
    if name == "spatial_tissue_graph":
        params.update(graph_mode="delaunay", max_radius=15)
    if name == "spatial_deconvolution":
        cells, raw, genes = synthetic_reference(cohort)
        path = inputs / "reference.h5ad"
        anndata.AnnData(
            raw,
            obs=pd.DataFrame(cells).set_index("cell_id"),
            var=pd.DataFrame(index=genes),
        ).write_h5ad(path)
        declarations["reference"] = _admission(path)
        params["method"] = "rctd"
    return declarations, params


DRS = {"scrna_lemur_de", "scrna_nebula_glmm", "scrna_pseudobulk_dreamlet"}
MILO = {"scrna_milo_da", "scrna_milode"}


def _single_cell(inputs, name):
    import numpy as np

    from tests.test_m2_1_e2e import _brain
    from tests.test_m2_2_e2e import _data

    path = inputs / "cells.h5ad"
    data = _data() if name in MARKERS else _brain()
    if name == "scrna_cadet":
        data.obs["donor"] = data.obs["unit"]
    if name in DRS | MILO:
        donor = np.repeat(np.arange(8), len(data) // 8)
        data.obs["donor"] = ["d" + str(i) for i in donor]
        data.obs["condition"] = np.where(donor < 4, "control", "case")
        data.obsm["X_pca"] = np.random.default_rng(61321).normal(size=(len(data), 5))
    data.write_h5ad(path)
    params = {
        "scrna_clusterde": {"batch_key": "batch"},
        "scrna_cadet": {"target_feature": "g0", "unit_key": "unit"},
        "scrna_doublets": {"expected_rates": {"a": 0.05, "b": 0.08}},
        "scrna_milo_da": {"reference": "control", "test": "case", "d": 5, "k": 20},
        "scrna_pseudobulk_dreamlet": {"numerator": "case", "denominator": "control"},
    }.get(name, {})
    if name in MARKERS:
        import hashlib

        from tests.test_m2_2_e2e import marker_reference

        extra = marker_reference(
            inputs, data, name, hashlib.sha256(path.read_bytes()).hexdigest()
        )
        materials = {"expression": _admission(path)}
        if extra:
            key, reference = extra
            materials[key] = declared(reference, "reference_only")
        return materials, params
    if name in DRS:
        return {"expression": _admission(path)}, {
            "numerator": "case",
            "denominator": "control",
        }
    if name in MILO:
        embedding = data.copy()
        if name == "scrna_milo_da":
            return {"embedding": _admission(path)}, {
                "reference": "control",
                "test": "case",
                "k": 20,
                "d": 5,
            }
        from anndata import AnnData

        embedding = AnnData(
            data.obsm["X_pca"].copy(),
            obs=data.obs.copy(),
            obsm={"X_pca": data.obsm["X_pca"].copy()},
        )
        latent = inputs / "embedding.h5ad"
        embedding.write_h5ad(latent)
        materials = {"embedding": declared(latent, "integrated_latent_or_graph")}
        if name == "scrna_milode":
            materials["expression"] = _admission(path)
        return materials, {"reference": "control", "test": "case", "k": 20, "d": 5}
    return {"expression": _admission(path)}, params


def _sources(inputs, name):
    if name in {
        "bulk_de",
        "bulk_continuous_contrast",
        "rna_pathway_camera",
        "matrix_audit",
    }:
        return _classical(inputs, name)
    if name in {
        "scrna_annotate_cells",
        "scrna_integrate_qualified",
        "scrna_cross_species_integrate",
    }:
        return _integration(inputs, name)
    if name in SPATIAL:
        return _spatial(inputs, name)
    if name in BULK:
        from tests.test_m4_1_bulk_hardening_e2e import _case

        _, params, files = _case(
            inputs, "multiclass" if name == "phenotype_prediction" else name
        )
        bodies = {}
        for port, (path, kind, rep) in files.items():
            body = declared(path, rep)
            body["input"]["file_kind"] = kind
            if port.startswith("external_"):
                body["input"]["investigation_role"] = "external_replication_cohort"
            bodies[port] = body
        return bodies, params
    if name in WAVE4:
        from devbench.mcp.registry_m2_wave4 import ports
        from tests.test_m2_4_e2e import fixture

        paths, params = fixture(inputs, name)
        return {
            port: declared(paths[port], rep) for port, (rep, _) in ports(name).items()
        }, params
    if name in COMPOSITION:
        from tests.test_m2_3_e2e import _input, _spec

        source = inputs / "composition.json"
        source.write_text(_input().model_dump_json())
        params = (
            _spec().model_dump(mode="json")
            if name == "scrna_sccoda"
            else {
                "baseline_condition": "vehicle",
                "target_condition": "treated",
                "transform": "asin",
            }
        )
        return {"composition": declared(source, "derived_summary")}, params
    return _single_cell(inputs, name)


@pytest.mark.parametrize(
    "operation",
    sorted(
        WAVE4
        | BULK
        | QC
        | MARKERS
        | COMPOSITION
        | SPATIAL
        | DRS
        | MILO
        | {
            "bulk_de",
            "bulk_continuous_contrast",
            "rna_pathway_camera",
            "matrix_audit",
            "scrna_annotate_cells",
            "scrna_integrate_qualified",
            "scrna_cross_species_integrate",
        }
    ),
)
def test_installed_milestone_worker(request, workspace_tmp_path, operation):
    exercise_installed(request, workspace_tmp_path, operation, _sources)


def _classical(inputs, name):
    from tests.test_installed_plugin_tier_a_graph import _bulk_input
    from tests.test_mcp_kernel_registry import _inputs

    if name in {"bulk_de", "matrix_audit"}:
        _, files = _bulk_input(inputs)
        expression = _admission(files[0]["path"])
        if name == "matrix_audit":
            return {"expression": expression}, {}
        return {
            "expression": expression,
            "metadata": declared(files[1]["path"], "metadata_only"),
        }, {
            "biological_unit": "donor",
            "biological_unit_column": "donor",
            "condition_column": "condition",
            "numerator": "B",
            "denominator": "A",
        }
    bindings, params = _inputs(inputs)
    bodies = {
        port: declared(
            o["path"],
            {
                "expression": "size_factor_normalized",
                "metadata": "metadata_only",
                "reference": "reference_only",
            }[port],
        )
        for port, o in bindings.items()
    }
    if name == "bulk_continuous_contrast":
        del bodies["reference"]
        params["biological_unit"] = "donor"
    return bodies, params


def _integration(inputs, name):
    import hashlib
    import json

    import numpy as np

    from devbench.analysis.checkpoints import digest
    from tests.test_m2_2_e2e import _data

    data = _data()
    data.obs["batch"] = np.where(np.arange(len(data)) % 4 < 2, "b1", "b2")
    cross = name == "scrna_cross_species_integrate"
    if cross:
        data.obs["species_taxon_id"] = np.where(data.obs.batch == "b1", 9606, 10090)
    expression = inputs / "query.h5ad"
    data.write_h5ad(expression)
    bodies = {"expression": _admission(expression)}
    if name == "scrna_annotate_cells":
        data.obs_names = ["ref-" + n for n in data.obs_names]
        data.obs["donor"] = "ref-" + data.obs.donor.astype(str)
        atlas = inputs / "atlas.h5ad"
        data.write_h5ad(atlas)
        bodies["reference"] = declared(atlas, "reference_only")
        return bodies, {
            "method": "marker_panel",
            "panels": {"glia": ["g0", "g1"], "neurons": ["g2", "g3"]},
            "label_provenance": "frozen_external_reference",
            "truth_key": "cell_type",
            "calibration_donors": ["d0", "d1"],
        }
    names = list(data.obs_names)
    labels = inputs / "labels.json"
    labels.write_text(json.dumps(dict(zip(names, data.obs.cell_type, strict=True))))
    bodies["labels"] = declared(labels, "metadata_only")

    def sha(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()

    qual = inputs / "qualification.json"
    qual.write_text(
        json.dumps(
            {
                "format": "devbench.integration-label-verification/1",
                "actor": "synthetic-reviewer",
                "rationale": "Independent synthetic labels",
                "label_origin": "independent_assignment",
                "source_sha256": digest(list(data.obs.cell_type)),
                "labels_sha256": sha(labels),
                "selected_sha256": sha(expression),
                "cell_axis_sha256": digest(names),
            }
        )
    )
    bodies["label_qualification"] = declared(qual, "reference_only")
    params = {"n_pcs": 4, "method": "harmony"}
    if cross:
        params["regime"] = "close_mammals"
        groups = {
            f"o{i}": {"9606": [f"g{i}"], "10090": [f"g{i + 20}"]} for i in range(20)
        }
        groups["o0"]["10090"].append("g40")
        hom = inputs / "homology.json"
        hom.write_text(
            json.dumps(
                {
                    "orthogroups": groups,
                    "manifest": {
                        "homology_policy": "ensembl_in_paralogs",
                        "ensembl_release": "112",
                        "assembly_ids": ["GRCh38", "GRCm39"],
                        "species_taxon_ids": [9606, 10090],
                        "paralog_collapse_rule": (
                            "include_in_paralogs_one2many_max_expr"
                        ),
                    },
                }
            )
        )
        bodies["homology"] = declared(hom, "reference_only")
    return bodies, params


def downstream_sources(inputs, name):
    import json

    sources, params = _classical(inputs, "bulk_continuous_contrast")
    if name == "rna_decoupler_consensus":
        network = inputs / "regulons.json"
        network.write_text(
            json.dumps(
                {
                    "species": "human",
                    "version": "fixture",
                    "edges": [
                        {
                            "source": factor,
                            "target": f"g{i}",
                            "weight": 1 if i % 3 else -1,
                        }
                        for factor, start in (("A", 0), ("B", 9), ("C", 16))
                        for i in range(start, start + 12)
                    ],
                }
            )
        )
    else:
        motif = name == "network_motif_enrichment"
        network = inputs / "motifs.tsv" if motif else inputs / "edges.tsv"
        network.write_text(
            "gene\tmotif\thit\n"
            + "".join(f"g{i}\tm\t{int(i < 10)}\n" for i in range(36))
            if motif
            else "tf\ttarget\n" + "".join(f"signal\tg{i}\n" for i in range(10))
        )
    sources["reference"] = declared(network, "reference_only")
    return sources, params


@pytest.mark.parametrize(
    "operation",
    [
        "rna_decoupler_consensus",
        "network_regulon_enrichment",
        "network_motif_enrichment",
    ],
)
def test_installed_effects_to_network(request, workspace_tmp_path, operation):
    exercise_installed(request, workspace_tmp_path, operation, downstream_sources)
