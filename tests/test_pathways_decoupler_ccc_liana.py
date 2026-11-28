"""Synthetic B5/B9 custody, exact consensus, paired-assay and donor gates."""

import json
from hashlib import sha256

import anndata as ad
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from scipy.stats import hypergeom

from devbench.core.rna_pathway_analysis import TestedGeneUniverse as Universe
from devharness_server.tools_network import motif_enrichment, regulon_enrichment
from rna_kernels import pathways
from rna_kernels import scrna_ccc_liana as ccc
from rna_kernels.network import verified_enrichment_scope


def dump(path, value):
    path.write_text(json.dumps(value))
    return path


def inputs(tmp_path):
    genes = [f"G{i}" for i in range(12)]
    y = np.array([-1.0, 3.0, 0.0, 2.0, -2.0, 1.0, 4.0, -1.0, 3.5, -5.0, 1.0, -3.0])
    table = pa.table(
        {
            "gene_id": genes + ["filtered"],
            "effect": [*np.sign(y), None],
            "estimate_status": ["estimated"] * 12 + ["filtered"],
            "p_value": [*(10.0 ** (-np.abs(y))), None],
            "q_value": [1.0] * 12 + [None],
            "wald_stat": [*y, None],
            "moderated_t": [*y, None],
        }
    )
    path = tmp_path / "stats.parquet"
    pq.write_table(table, path)
    universe = Universe(
        genes=tuple(genes),
        result_receipt_sha256="1" * 64,
        gene_statistics_sha256=sha256(path.read_bytes()).hexdigest(),
        filter_receipt_sha256="3" * 64,
    )
    ref = {
        "species": "human",
        "version": "v1",
        "edges": [
            {"source": a, "target": genes[i], "weight": w}
            for a, ii, ww in [
                ("A", [0, 2, 3, 6], [-1, 2, 1, 3]),
                ("B", [1, 2, 3, 8], [1, 1, -1, 1]),
                ("C", [2, 4, 5, 7], [-1, 2, 1, -3]),
            ]
            for i, w in zip(ii, ww, strict=True)
        ],
    }
    return {
        "statistics": path,
        "tested_universe": dump(
            tmp_path / "universe.json", universe.model_dump(mode="json")
        ),
        "reference": dump(tmp_path / "ref.json", ref),
    }


@pytest.mark.parametrize("tool", [regulon_enrichment, motif_enrichment])
def test_standalone_inflated_universe_is_refused_before_opening_reference(
    tmp_path, tool
):
    tested = [f"G{i}" for i in range(8)]
    selected = tested[:3]
    inflated = [f"G{i}" for i in range(1000)]
    assert hypergeom.sf(2, 1000, 3, 3) == pytest.approx(6.018e-9, rel=1e-4)
    assert hypergeom.sf(2, 8, 3, 3) == pytest.approx(0.01785714)
    universe = Universe(
        genes=tuple(tested),
        selected=tuple(selected),
        result_receipt_sha256="1" * 64,
        gene_statistics_sha256="2" * 64,
        filter_receipt_sha256="3" * 64,
    )
    with pytest.raises(PermissionError, match="upstream DE"):
        tool(selected, tested, str(tmp_path / "absent"))
    with verified_enrichment_scope(universe, lambda u: u == universe):
        with pytest.raises(PermissionError, match="differ"):
            tool(selected, inflated, str(tmp_path / "absent"))
    # Reference calls document both numerical outcomes on genuinely distinct
    # synthetic fitted families. The eight-gene receipt can authorize only one.
    for genes, expected, token in [(tested, 1 / 56, "1"), (inflated, 6.018e-9, "4")]:
        receipt = Universe(
            genes=tuple(genes),
            selected=tuple(selected),
            result_receipt_sha256=token * 64,
            gene_statistics_sha256=sha256(" ".join(genes).encode()).hexdigest(),
            filter_receipt_sha256="3" * 64,
        )
        ref = tmp_path / "reference.tsv"
        if tool == regulon_enrichment:
            ref.write_text("tf\ttarget\n" + "".join(f"TF\t{g}\n" for g in selected))
        else:
            ref.write_text(
                "gene\tmotif\thit\n"
                + "".join(f"{g}\tM\t{int(g in selected)}\n" for g in genes)
            )
        with verified_enrichment_scope(
            receipt, lambda u, expected=receipt: u == expected
        ):
            result = tool(selected, genes, str(ref))
        assert result["evidence_relation"] == (
            "curated_tf_target" if tool == regulon_enrichment else "motif_presence"
        )
        assert result["results"][0]["p_value"] == pytest.approx(expected, rel=1e-4)
        assert result["results"][0]["q_value"] == result["results"][0]["p_value"]
        assert (
            result["provenance"]["result_receipt_sha256"]
            == receipt.result_receipt_sha256
        )


@pytest.mark.parametrize("basis", ["signed_logp", "wald_stat", "moderated_t"])
def test_explicit_python_consensus_preserves_all_estimated_ranks_and_bh(
    tmp_path, basis
):
    paths = inputs(tmp_path)
    outputs = tmp_path / "out"
    outputs.mkdir()
    files = pathways.run_m2(
        "rna_decoupler_consensus",
        paths,
        {"method": "python_consensus", "rank_basis": basis, "min_targets": 2},
        outputs,
        epistemic_purpose="method_benchmark",
    )
    fit = json.loads(files["result"].read_text())
    assert fit["evidence_relation"] == "curated_tf_target"
    assert fit["tested_gene_count"] == 12
    assert fit["tested_sources"] == 3
    assert all(0 <= r["p_value"] <= r["q_value"] <= 1 for r in fit["rows"])
    assert fit["method"] == "python_consensus" and fit["package_version"] is None
    assert fit["causal"] is False
    # All three sources have identical signed memberships across basis fixtures.
    for r in fit["rows"]:
        assert r["wsum"] == pytest.approx({"A": 15, "B": 4.5, "C": 0}[r["source"]])


def test_statistics_hash_and_order_checked(tmp_path):
    paths = inputs(tmp_path)
    u = json.loads(paths["tested_universe"].read_text())
    u["genes"].reverse()
    dump(paths["tested_universe"], u)
    with pytest.raises(PermissionError, match="ordered"):
        pathways._ranked_statistics(paths, "signed_logp")
    paths["statistics"].write_bytes(b"edited")
    with pytest.raises(PermissionError, match="receipt"):
        pathways._ranked_statistics(paths, "signed_logp")


def test_native_decoupler_consensus_matches_independent_numpy(tmp_path):
    pytest.importorskip("decoupler")
    paths = inputs(tmp_path)
    base = {"rank_basis": "signed_logp", "min_targets": 2}
    native, _, _ = pathways._decoupler(paths, pathways.DecouplerParameters(**base))
    reference, _, _ = pathways._decoupler(
        paths, pathways.DecouplerParameters(**base, method="python_consensus")
    )
    for a, b in zip(native["rows"], reference["rows"], strict=True):
        assert a["source"] == b["source"]
        for field in ("score", "p_value", "q_value", "ulm", "mlm", "wsum"):
            assert a[field] == pytest.approx(b[field], abs=1e-5)


def cellular_fixture(tmp_path, n_donor=3):
    rng = np.random.default_rng(2)
    features = ["L1", "L2", "R1", "R2", "X", "Y", "Z", "U"]
    types = np.tile(np.repeat(["A", "B"], 8), n_donor)
    obs = pd.DataFrame(
        {
            "cell_type": types,
            "donor_id": np.repeat([f"D{i}" for i in range(n_donor)], 16),
            "condition": np.repeat(
                ["control" if i % 2 else "case" for i in range(n_donor)], 16
            ),
        },
        index=[f"C{i}" for i in range(len(types))],
    )
    values = rng.poisson(3, (len(types), len(features))).astype(float)
    values[types == "A", :2] += 5
    values[types == "B", 2:4] += 5
    data = ad.AnnData(values, obs=obs, var=pd.DataFrame(index=features))
    data.write_h5ad(tmp_path / "counts.h5ad")
    data.X = np.log1p(values / values.sum(axis=1, keepdims=True) * 10000)
    data.write_h5ad(tmp_path / "norm.h5ad")
    ref = {
        "species": "human",
        "version": "v1",
        "interactions": [
            {"ligand_complex": ["L1", "L2"], "receptor_complex": ["R1", "R2"]},
            {"ligand_complex": ["X"], "receptor_complex": ["Y"]},
            {"ligand_complex": ["Y"], "receptor_complex": ["R1"]},
            {"ligand_complex": ["U"], "receptor_complex": ["Z"]},
        ],
    }
    return {
        "expression": tmp_path / "norm.h5ad",
        "reference": dump(tmp_path / "lr.json", ref),
    }


def test_native_liana_five_method_multisubunit_consensus(tmp_path):
    pytest.importorskip("liana")
    paths = cellular_fixture(tmp_path)
    outputs = tmp_path / "out"
    outputs.mkdir()
    files = ccc.run_m2(
        "scrna_ccc_liana",
        paths,
        {"permutations": 10},
        outputs,
        epistemic_purpose="exploratory",
    )
    fit = json.loads(files["result"].read_text())
    assert fit["evidence_relation"] == "coexpression_association"
    assert len(fit["methods"]) == 5
    assert fit["causal"] is False and fit["contact_established"] is False
    assert any(
        r["ligand_complex"] == "L1_L2"
        and r["receptor_complex"] == "R1_R2"
        and r["donors_observed"] == 3
        for r in fit["rows"]
    )


def test_multinichenet_uses_donors_before_native_solver(tmp_path):
    paths = cellular_fixture(tmp_path, n_donor=2)
    ref = json.loads(paths["reference"].read_text())
    ref["ligand_targets"] = [{"ligand": "X", "target": "U", "weight": 1}]
    dump(paths["reference"], ref)
    with pytest.raises(ValueError, match="three donors"):
        ccc.run_m2(
            "scrna_multinichenet",
            {"counts": tmp_path / "counts.h5ad", "reference": paths["reference"]},
            {"baseline_condition": "control", "target_condition": "case"},
            tmp_path,
            epistemic_purpose="exploratory",
        )
    with pytest.raises(ValueError, match="integer_counts"):
        ccc.run_m2(
            "scrna_multinichenet",
            {"counts": paths["expression"], "reference": paths["reference"]},
            {"baseline_condition": "control", "target_condition": "case"},
            tmp_path,
            epistemic_purpose="exploratory",
        )


def test_scenic_rejects_nonpaired_cells_before_solver(tmp_path):
    paths = cellular_fixture(tmp_path)
    atac = ad.read_h5ad(paths["expression"])
    atac.obs_names = ["other" + i for i in atac.obs_names]
    paths["accessibility"] = tmp_path / "atac.h5ad"
    atac.write_h5ad(paths["accessibility"])
    with pytest.raises(ValueError, match="matched and ordered"):
        pathways.run_m2(
            "rna_scenic_plus", paths, {}, tmp_path, epistemic_purpose="exploratory"
        )


def scenic_fixture(tmp_path):
    rng = np.random.default_rng(5)
    factors = rng.uniform(0.2, 3, (80, 4))
    regions = [f"chr1:{1000 + i * 200}-{1150 + i * 200}" for i in range(48)]
    genes = [f"TF{i}" for i in range(4)] + [f"G{i}" for i in range(48)]
    expr = np.maximum(
        0,
        np.column_stack((factors, factors[:, np.arange(48) % 4]))
        + rng.normal(0, 0.2, (80, 52)),
    )
    peaks = np.maximum(0, factors[:, np.arange(48) % 4] + rng.normal(0, 0.19, (80, 48)))
    meta = pd.DataFrame(
        {"donor_id": np.repeat(["D1", "D2", "D3", "D4"], 20)},
        index=[f"C{i}" for i in range(80)],
    )
    paths = {
        "expression": tmp_path / "rna.h5ad",
        "accessibility": tmp_path / "atac.h5ad",
        "reference": tmp_path / "scenic.json",
    }
    for port, matrix, axis in (
        ("expression", expr, genes),
        ("accessibility", peaks, regions),
    ):
        ad.AnnData(matrix, obs=meta.copy(), var=pd.DataFrame(index=axis)).write_h5ad(
            paths[port]
        )
    ref = {
        "species": "human",
        "genome_build": "fixture",
        "version": "v1",
        "cistromes": [
            {"tf": genes[i % 4], "region": reg} for i, reg in enumerate(regions)
        ],
        "search_space": [
            {"region": regions[r], "gene": g}
            for i, g in enumerate(genes[4:])
            for r in (i, (i + 4) % 48, (i + 1) % 48)
        ],
    }
    dump(paths["reference"], ref)
    return paths, {"min_target_genes": 3, "permutations": 50}


def multinichenet_fixture(tmp_path):
    rng = np.random.default_rng(3121)
    cells, donors = 48, 10
    ligands = [f"L{i}" for i in range(28)]
    receptors = [f"R{i}" for i in range(28)]
    targets = [f"G{i}" for i in range(200)]
    genes = ligands + receptors + targets
    obs = pd.DataFrame(
        {
            "donor_id": np.repeat([f"D{i}" for i in range(donors)], cells),
            "cell_type": np.tile(np.repeat(["S", "R"], cells // 2), donors),
            "condition": np.repeat(["control", "case"], donors * cells // 2),
        },
        index=[f"C{i}" for i in range(donors * cells)],
    )
    base = rng.uniform(1, 8, size=(2, len(genes)))
    planted = np.r_[np.arange(6), np.arange(28, 34), np.arange(56, 85)]
    depleted = np.r_[np.arange(6, 12), np.arange(34, 40), np.arange(85, 114)]
    donor_effects = rng.lognormal(0, 0.1, (donors, len(genes)))
    means = (
        base[(obs.cell_type == "R").astype(int)]
        * donor_effects[np.repeat(np.arange(donors), cells)]
    )
    means[np.ix_(obs.condition.eq("case"), planted)] *= 4
    means[np.ix_(obs.condition.eq("case"), depleted)] *= 0.20
    counts = rng.poisson(means).astype(np.int32)
    paths = {"counts": tmp_path / "niche.h5ad", "reference": tmp_path / "niche.json"}
    ad.AnnData(counts, obs=obs, var=pd.DataFrame(index=genes)).write_h5ad(
        paths["counts"]
    )
    weights = rng.uniform(0.01, 0.5, (len(targets), len(ligands)))
    weights[:29, :6] += 1
    ref = {
        "species": "human",
        "version": "v1",
        "interactions": [
            {"ligand_complex": [ligand], "receptor_complex": [receptors[i]]}
            for i, ligand in enumerate(ligands)
        ],
        "ligand_targets": [
            {"ligand": ligand, "target": target, "weight": float(weights[i, j])}
            for i, target in enumerate(targets)
            for j, ligand in enumerate(ligands)
        ],
    }
    dump(paths["reference"], ref)
    return paths, {
        "baseline_condition": "control",
        "target_condition": "case",
        "min_cells": 10,
    }


def test_native_scenic_enhancer_driven_network(tmp_path):
    from pathlib import Path

    if not Path("/opt/scenic/bin/python").is_file():
        pytest.skip("Requires SCENIC+ worker interpreter")
    paths, params = scenic_fixture(tmp_path)
    output = tmp_path / "fit"
    output.mkdir()
    files = pathways.run_m2(
        "rna_scenic_plus", paths, params, output, epistemic_purpose="exploratory"
    )
    fit = json.loads(files["result"].read_text())
    assert fit["evidence_relation"] == "enhancer_linked_grn"
    assert fit["status"] == "completed" and fit["direct_binding_established"] is False
    assert any(row["tf"] == "TF0" and row["gene"] == "G0" for row in fit["rows"])
    assert json.loads(files["plot_sidecar"].read_text())["donor_count"] == 4


def test_native_multinichenet_receiver_targets(tmp_path):
    import shutil
    import subprocess

    rscript = shutil.which("Rscript")
    if (
        not rscript
        or subprocess.run(
            [
                rscript,
                "--vanilla",
                "-e",
                "quit(status=!requireNamespace('multinichenetr',quietly=TRUE))",
            ],
            capture_output=True,
            timeout=120,
        ).returncode
    ):
        pytest.skip("Requires MultiNicheNet worker library")
    paths, params = multinichenet_fixture(tmp_path)
    output = tmp_path / "fit"
    output.mkdir()
    files = ccc.run_m2(
        "scrna_multinichenet", paths, params, output, epistemic_purpose="exploratory"
    )
    fit = json.loads(files["result"].read_text())
    assert (
        fit["status"] == "completed"
        and fit["minimum_donors_per_condition_cell_type"] == 5
    )
    assert fit["evidence_relation"] == "coexpression_association"
    assert fit["contact_established"] is False and fit["causal"] is False
    assert any(
        row["ligand"] == "L4" and row["target"] == "G0" and row["receiver_activity"] > 0
        for row in fit["rows"]
    )


def test_caller_created_ora_request_does_not_confer_execution_authority(tmp_path):
    from devbench.core._hashing import contract_json_bytes
    from devbench.core.rna_pathway_analysis import (
        GeneSet,
        PathwayPlan,
        PathwayRequest,
        admit_pathway_request,
        execute_ora,
    )

    genes = tuple(f"G{i}" for i in range(8))
    universe = Universe(
        genes=genes,
        selected=genes[:3],
        result_receipt_sha256="1" * 64,
        gene_statistics_sha256="2" * 64,
        filter_receipt_sha256="3" * 64,
    )
    plan = PathwayPlan(
        method="ora",
        collection_id="fixture",
        collection_version="1",
        gene_sets=(GeneSet(set_id="TF", genes=genes[:3]),),
        min_set_size=2,
    )
    admitted = admit_pathway_request(
        plan,
        universe=universe,
        foreground=universe.selected,
        verify_universe=lambda candidate: candidate == universe,
    )
    assert execute_ora(admitted).results[0].p_value == pytest.approx(1 / 56)
    for forged in (
        admitted.model_copy(),
        PathwayRequest.model_validate_json(admitted.model_dump_json()),
    ):
        for run in (execute_ora, pathways.execute_pathway_request):
            with pytest.raises(PermissionError, match="verified host admission"):
                run(forged)
    inflated = universe.model_copy(
        update={"genes": tuple(f"G{i}" for i in range(1000))}
    )
    forged = admitted.model_copy(update={"universe": inflated})
    payload = contract_json_bytes(forged.model_dump(mode="json"))
    (tmp_path / "request.json").write_bytes(payload)
    with pytest.raises(PermissionError, match="verified host admission"):
        pathways.run_mounted_pathways(tmp_path, tmp_path, sha256(payload).hexdigest())


def test_real_dispatcher_de_then_standalone_and_staged_enrichment(workspace_tmp_path):
    import csv
    from copy import deepcopy

    from devbench.study.biology_broker import BiologyBroker
    from devbench.study.broker import BrokerPolicy
    from devharness_server.dispatcher import ToolDispatcher
    from tests.test_registered_bulk_contrast import bulk_inputs

    root = workspace_tmp_path
    task, files, options = bulk_inputs(root)
    with files["expression"].open() as stream:
        records = list(csv.reader(stream))
    for row in records[4:]:
        row[1:] = [1, 2, 1, 2] * 2
    with files["expression"].open("w", newline="") as stream:
        csv.writer(stream).writerows(records)
    selected = task["gene_ids"][:3]
    tested = task["gene_ids"]
    ref = root / "regulon.tsv"
    ref.write_text("tf\ttarget\n" + "".join(f"TF\t{g}\n" for g in selected))
    args = {
        "selected_genes": selected,
        "background_genes": tested,
        "reference_path": str(ref),
    }
    fit_args = {
        "counts_path": str(files["expression"]),
        "metadata_path": str(files["metadata"]),
        "public_task": task,
        "options": options,
    }
    public = deepcopy(task)
    public["questions"][0]["target_id"] = "regulon_membership"
    public["context"].update(
        nested_observation_roles=["cell"],
        enrichment_query_gene_ids=selected,
        enrichment_background_gene_ids=tested,
        enrichment_query_selection={"query_count": 3, "foreground_q_max": 0.05},
    )
    public["input_sha256"] = "a" * 64
    public.update(
        expression_path=fit_args["counts_path"],
        metadata_path=fit_args["metadata_path"],
        public_annotations_path=str(files["annotations"]),
    )
    dump(
        files["annotations"],
        {
            "regulon_annotation": {
                "version": "fixture",
                "memberships": [
                    {"tf_id": "TF", "target_id": gene} for gene in selected
                ],
            }
        },
    )
    paths = [
        public[k]
        for k in ("expression_path", "metadata_path", "public_annotations_path")
    ]
    policy = BrokerPolicy(
        condition="optional",
        input_sha256=public["input_sha256"],
        measurement_type="continuous",
        gene_ids=tuple(tested),
        population_inference_allowed=True,
        timeout_sec=60,
        implementation_sha256="b" * 64,
    )
    broker = BiologyBroker(
        policy,
        {p: p for p in paths},
        root / "broker",
        public_task=public,
        allow_data_execution=True,
    )
    try:
        dispatcher = broker.dispatcher
        with pytest.raises(PermissionError, match="upstream DE"):
            dispatcher.execute("regulon_enrichment", args)
        fit = json.loads(dispatcher.execute("bulk_condition_contrast", fit_args))
        rows = fit["target_results"][0]["payload"]["gene_statistics"]
        assert [r["gene_id"] for r in rows if r["q_value"] <= 0.05] == selected
        answer = json.loads(dispatcher.execute("regulon_enrichment", args))
        assert answer["results"][0]["p_value"] == pytest.approx(1 / 220)
        staged = broker.execute("regulon_enrichment", {})
        assert staged["status"] == "succeeded", staged
        target = staged["result"]["target_results"][0]
        assert target["payload"]["enrichment_results"][0]["p_value"] == pytest.approx(
            1 / 220
        )
        assert (
            staged["result"]["diagnostics"]["regulon_membership"]["de_receipt_sha256"]
            == answer["provenance"]["result_receipt_sha256"]
        )
        with pytest.raises(PermissionError, match="differ"):
            dispatcher.execute(
                "regulon_enrichment",
                {**args, "background_genes": tested + ["out_of_family"]},
            )
        with pytest.raises(PermissionError, match="upstream DE"):
            ToolDispatcher(root).execute("regulon_enrichment", args)
        files["expression"].write_text("changed after fit")
        with pytest.raises(PermissionError, match="changed"):
            dispatcher.execute("regulon_enrichment", args)
    finally:
        broker.close()
