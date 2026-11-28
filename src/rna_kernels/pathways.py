"""Fixed mounted worker for curated RNA pathway and signed-regulon analyses."""

from __future__ import annotations

import argparse
import re
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import Field

from devbench.core._files import read_bounded_file, read_bounded_json
from devbench.core._hashing import contract_json_bytes
from devbench.core.rna_pathway_analysis import (
    CameraInput,
    GeneSet,
    Identifier,
    PathwayRequest,
    PathwayResult,
    PathwayRow,
    RankBasis,
    TestedGeneUniverse,
    _execute_admitted_ora,
    eligible_members,
    fitted_pathway_rank,
    not_tested,
    require_live_mounted_admission,
    require_pathway_admission,
    result_for_request,
    testable_set,
    with_bh,
)
from devbench.core.scientific_types import FrozenContract

SUMMARY_FORMAT = "devbench.mounted-pathways-summary/1"
MAX_REQUEST_BYTES = 32_000_000
MAX_MATRIX_BYTES = 100_000_000
MAX_RESULT_BYTES = 8_000_000
_DRIVER = Path(__file__).resolve().parent / "r" / "rna_pathways.R"
_R_SCRIPT = Path("/usr/local/bin/Rscript")
_R_PATHS = "/opt/rna/pathway-R-library:/opt/rna/scrna-R-library:/opt/rna/R-library"
_VERSIONS = {"camera": "3.68.5", "fgsea": "1.38.0", "decoupleR": "2.17.0"}


def _checked_matrix(
    path: Path,
    expected: str,
    rows: int,
    columns: int,
) -> tuple[bytes, np.ndarray]:
    size = rows * columns * 8
    if not 0 < size <= MAX_MATRIX_BYTES:
        raise ValueError("CAMERA input exceeds the mounted matrix budget")
    payload = read_bounded_file(path, size)
    if len(payload) != size or sha256(payload).hexdigest() != expected:
        raise ValueError("CAMERA input differs from its dimensions or receipt digest")
    matrix = np.frombuffer(payload, dtype="<f8").reshape((rows, columns))
    if not np.isfinite(matrix).all():
        raise ValueError("CAMERA input contains nonfinite values")
    return payload, matrix


def _camera_payload(
    source: CameraInput,
    expression_path: Path | None,
    design_path: Path | None,
) -> dict[str, bytes]:
    if expression_path is None or design_path is None:
        raise ValueError("CAMERA requires aligned expression and design files")
    n = len(source.samples)
    columns = len(source.contrast)
    design_payload, design = _checked_matrix(
        design_path, source.design_sha256, n, columns
    )
    if n - columns < 2 or np.linalg.matrix_rank(design) != columns:
        raise ValueError("CAMERA requires a full-rank design with residual df >= 2")
    if source.design_scope == "blocked":
        _check_unit_blocks(design, source.biological_units)
    expression_payload, _ = _checked_matrix(
        expression_path,
        source.expression_sha256,
        len(source.genes),
        n,
    )
    return {"expression.bin": expression_payload, "design.bin": design_payload}


def _check_unit_blocks(design: np.ndarray, units: tuple[str, ...]) -> None:
    levels, inverse = np.unique(units, return_inverse=True)
    if len(levels) > design.shape[1]:
        raise ValueError("Repeated units require corresponding fixed blocks")
    indicators = np.eye(len(levels))[inverse]
    fitted = design @ np.linalg.lstsq(design, indicators, rcond=None)[0]
    if not np.allclose(fitted, indicators, atol=1e-8, rtol=0):
        raise ValueError("Repeated units require corresponding fixed blocks")


def _set_payload(item: GeneSet, members: tuple[str, ...]) -> dict[str, Any]:
    payload: dict[str, Any] = {"set_id": item.set_id, "members": members}
    if item.weights is not None:
        weights = dict(zip(item.genes, item.weights, strict=True))
        payload["weights"] = tuple(weights[gene] for gene in members)
    return payload


def _solver_payload(
    request: PathwayRequest,
    memberships: tuple[tuple[str, ...], ...],
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "method": request.method,
        "genes": request.genes,
        "sets": [
            _set_payload(item, members)
            for item, members in zip(request.plan.gene_sets, memberships, strict=True)
            if testable_set(request, members)
        ],
        "min_set_size": request.plan.min_set_size,
        "max_set_size": request.plan.max_set_size,
        "seed": request.plan.seed,
    }
    if request.camera is not None:
        body.update(
            contrast=request.camera.contrast, samples=len(request.camera.samples)
        )
    else:
        body["scores"] = request.ranked_scores
    return body


def _invoke_solver(
    workspace: Path,
    solver: dict[str, Any],
    binaries: dict[str, bytes],
) -> dict[str, Any]:
    if workspace.resolve() != workspace or not workspace.is_absolute():
        raise ValueError("Pathway worker requires an absolute staging directory")
    with tempfile.TemporaryDirectory(prefix=".pathway-", dir=workspace) as scratch:
        directory = Path(scratch)
        (directory / "solver.json").write_bytes(contract_json_bytes(solver))
        for name, payload in binaries.items():
            (directory / name).write_bytes(payload)
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "R_LIBS_USER": _R_PATHS,
            "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "LC_ALL": "C.UTF-8",
            "TMPDIR": str(directory),
        }
        subprocess.run(
            [str(_R_SCRIPT), "--vanilla", str(_DRIVER), str(directory)],
            cwd=directory,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=240,
        )
        output = read_bounded_json(directory / "result.json", MAX_RESULT_BYTES)
        if not isinstance(output, dict):
            raise ValueError("Invalid pathway worker output")
    return output


def _unestimated(set_id: str, count: int) -> PathwayRow:
    return PathwayRow(
        set_id=set_id,
        tested_members=count,
        status="not_estimable",
        reason="registered_solver_estimate_unavailable",
    )


def _optional_number(raw: Mapping[str, Any], key: str) -> float | None:
    value = raw.get(key)
    if value is None:
        return None
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("Pathway worker returned nonfinite statistics")
    return float(value)


def _estimated_row(
    request: PathwayRequest,
    set_id: str,
    count: int,
    raw: dict[str, Any],
) -> PathwayRow:
    score = _optional_number(raw, "score")
    p = _optional_number(raw, "p_value")
    if request.method == "decoupleR":
        if score is None or p is not None:
            raise ValueError("Activity scores cannot carry confirmatory probabilities")
    elif p is None:
        return _unestimated(set_id, count)
    direction = raw.get("direction")
    if direction is None and score:
        direction = "up" if score > 0 else "down"
    return PathwayRow(
        set_id=set_id,
        tested_members=count,
        status="estimated",
        score=score,
        p_value=p,
        q_value=p,
        direction=direction,
        inter_gene_correlation=_optional_number(raw, "correlation"),
        variance_inflation=_optional_number(raw, "vif"),
    )


def _verified_rows(
    request: PathwayRequest,
    memberships: tuple[tuple[str, ...], ...],
    records: Any,
) -> tuple[PathwayRow, ...]:
    eligible = {
        item.set_id: len(members)
        for item, members in zip(request.plan.gene_sets, memberships, strict=True)
        if testable_set(request, members)
    }
    if not isinstance(records, list) or len(records) > len(eligible):
        raise ValueError("Invalid pathway solver hypothesis family")
    observed = {}
    for row in records:
        set_id = row["set_id"]
        count = eligible.get(set_id)
        if count is None or set_id in observed or row["tested_members"] != count:
            raise ValueError("Pathway solver changed the eligible set inventory")
        observed[set_id] = _estimated_row(request, set_id, count, row)
    family = []
    for item, members in zip(request.plan.gene_sets, memberships, strict=True):
        if item.set_id not in eligible:
            family.append(not_tested(item.set_id, members))
        else:
            family.append(
                observed.get(item.set_id) or _unestimated(item.set_id, len(members))
            )
    return with_bh(family) if request.method != "decoupleR" else tuple(family)


def execute_pathway_request(
    request: PathwayRequest,
    *,
    expression_path: Path | None = None,
    design_path: Path | None = None,
    workspace: Path | None = None,
) -> PathwayResult:
    """Execute only requests that passed the host's custody checks."""
    require_pathway_admission(request)
    return _execute_admitted_pathway(
        request,
        expression_path=expression_path,
        design_path=design_path,
        workspace=workspace,
    )


def _execute_admitted_pathway(
    request: PathwayRequest,
    *,
    expression_path: Path | None = None,
    design_path: Path | None = None,
    workspace: Path | None = None,
) -> PathwayResult:
    """Execute an admitted request only on the registered R version/package path."""
    if request.method == "ora":
        return _execute_admitted_ora(request)
    binaries = (
        _camera_payload(request.camera, expression_path, design_path)
        if request.camera is not None
        else {}
    )
    memberships = eligible_members(request)
    solver = _solver_payload(request, memberships)
    if not solver["sets"]:
        rows = tuple(
            not_tested(item.set_id, members)
            for item, members in zip(request.plan.gene_sets, memberships, strict=True)
        )
        return result_for_request(request, rows=rows)
    if workspace is None or not _R_SCRIPT.is_file():
        return result_for_request(
            request,
            status="unavailable",
            reason=f"pinned_{request.method}_unavailable",
        )
    try:
        output = _invoke_solver(workspace, solver, binaries)
        return _solver_result(request, output, memberships)
    except subprocess.TimeoutExpired:
        return result_for_request(
            request, status="failed", reason="pathway_solver_timeout"
        )
    except subprocess.CalledProcessError:
        return result_for_request(
            request, status="failed", reason="pathway_solver_failed"
        )
    except (OSError, ValueError, KeyError, TypeError):
        return result_for_request(
            request, status="failed", reason="pathway_solver_contract_failed"
        )


def _solver_result(
    request: PathwayRequest,
    output: dict[str, Any],
    memberships: tuple[tuple[str, ...], ...],
) -> PathwayResult:
    if output["status"] == "unavailable":
        return result_for_request(
            request,
            status="unavailable",
            reason=f"pinned_{request.method}_unavailable",
        )
    if (
        output["status"] != "completed"
        or output["version"] != _VERSIONS[request.method]
    ):
        raise ValueError("Pathway runtime differs from the frozen package identity")
    rows = _verified_rows(request, memberships, output["rows"])
    return result_for_request(request, rows=rows, package_version=output["version"])


def run_mounted_pathways(
    inputs: Path, outputs: Path, request_sha256: str
) -> dict[str, Any]:
    """Local compatibility entry point for a live, host-admitted request."""
    return _run_coordinator_mounted_pathways(
        inputs, outputs, request_sha256, verify_local=True
    )


def _run_coordinator_mounted_pathways(
    inputs: Path, outputs: Path, request_sha256: str, *, verify_local: bool = False
) -> dict[str, Any]:
    """Worker admission relies on the coordinator's retained request digest."""
    payload = read_bounded_file(inputs / "request.json", MAX_REQUEST_BYTES)
    if not re.fullmatch("[a-f0-9]{64}", request_sha256) or (
        sha256(payload).hexdigest() != request_sha256
    ):
        raise ValueError("Mounted pathway request hash mismatch")
    if verify_local:
        require_live_mounted_admission(request_sha256)
    request = PathwayRequest.model_validate_json(payload)
    if contract_json_bytes(request.model_dump(mode="json")) != payload:
        raise ValueError("Mounted pathway request must be the canonical typed document")
    names = {"request.json"}
    if request.camera is not None:
        names.update(("expression.bin", "design.bin"))
    if {entry.name for entry in inputs.iterdir()} != names:
        raise ValueError("Unexpected mounted pathway inputs")
    if (
        not outputs.is_absolute()
        or outputs.resolve() != outputs
        or any(outputs.iterdir())
    ):
        raise ValueError("Mounted pathway output directory must be empty and absolute")
    result = _execute_admitted_pathway(
        request,
        expression_path=inputs / "expression.bin",
        design_path=inputs / "design.bin",
        workspace=outputs,
    )
    data = contract_json_bytes(result.model_dump(mode="json"))
    if len(data) > MAX_RESULT_BYTES:
        raise ValueError("Mounted pathway results exceed the output budget")
    (outputs / "results.json").write_bytes(data)
    summary = {
        "format": SUMMARY_FORMAT,
        "operation": request.method,
        "request_sha256": request_sha256,
        "status": result.status,
        "reason": result.reason,
        "output_sha256": {"results.json": sha256(data).hexdigest()},
        "claim_scope": result.claim_scope,
    }
    (outputs / "summary.json").write_bytes(contract_json_bytes(summary))
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request_sha256")
    arguments = parser.parse_args(argv)
    _run_coordinator_mounted_pathways(
        Path("/inputs"), Path("/outputs"), arguments.request_sha256
    )
    return 0


class DecouplerParameters(FrozenContract):
    method: Literal["decoupler_v2", "python_consensus"] = "decoupler_v2"
    rank_basis: RankBasis = "signed_logp"
    min_targets: int = Field(ge=2, le=10000, default=5)


class ScenicParameters(FrozenContract):
    donor_key: Identifier = "donor_id"
    min_target_genes: int = Field(default=5, ge=2, le=1000)
    permutations: int = Field(default=1000, ge=10, le=10000)
    seed: int = Field(default=555, ge=0, lt=2**31)


PARAMETERS = {
    "rna_decoupler_consensus": DecouplerParameters,
    "rna_scenic_plus": ScenicParameters,
}


class NetworkEdge(FrozenContract):
    source: Identifier
    target: Identifier
    weight: float


class WeightedNetwork(FrozenContract):
    species: Identifier
    version: Identifier
    edges: tuple[NetworkEdge, ...] = Field(min_length=1, max_length=1000000)


def _ranked_statistics(paths, basis):
    import pyarrow.parquet as pq

    from rna_kernels.m2_contract import source_digest

    universe = TestedGeneUniverse.model_validate_json(
        read_bounded_file(paths["tested_universe"], MAX_REQUEST_BYTES)
    )
    if (
        universe.background_scope != "filtered_tested"
        or universe.selection_origin != "registered_de"
        or source_digest(paths["statistics"]) != universe.gene_statistics_sha256
    ):
        raise PermissionError("DE statistics differ from their tested-universe receipt")
    table = pq.ParquetFile(paths["statistics"], arrow_extensions_enabled=False)
    if table.metadata.num_rows > 100000:
        raise ValueError("DE statistics exceed the tested family budget")
    names = table.schema_arrow.names
    field = (
        ("effect" if "effect" in names else "log2_fold_change")
        if basis == "signed_logp"
        else basis
    )
    if field not in names:
        raise ValueError("Requested fitted ranking statistic unavailable")
    columns = ["gene_id", "estimate_status", "p_value", "q_value", field]
    scores = {}
    for batch in table.iter_batches(columns=columns, batch_size=1024):
        for row in batch.to_pylist():
            if row["estimate_status"] != "estimated":
                continue
            gene, p, q, value = (
                row[k] for k in ("gene_id", "p_value", "q_value", field)
            )
            if (
                gene in scores
                or not all(
                    type(x) in (int, float) and isfinite(x) for x in (p, q, value)
                )
                or not 0 <= p <= q <= 1
            ):
                raise ValueError("Invalid or duplicate fitted DE statistic")
            scores[gene] = fitted_pathway_rank(p, value, basis)
    if tuple(scores) != universe.genes:
        raise PermissionError("DE fitted rows differ from the ordered tested universe")
    if len(set(scores.values())) < 2:
        raise ValueError("Constant ranking statistic")
    return universe, np.array(list(scores.values()), dtype=float)


def _weighted_design(reference, genes, min_targets):
    import pandas as pd

    net = pd.DataFrame([e.model_dump() for e in reference.edges])
    if net.duplicated(["source", "target"]).any() or (net.weight == 0).any():
        raise ValueError("Duplicate or zero weighted network edge")
    eligible = net[net.target.isin(genes)]
    sizes = eligible.groupby("source").size()
    eligible = eligible[eligible.source.isin(sizes.index[sizes >= min_targets])]
    n_sources = eligible.source.nunique()
    if not n_sources or len(genes) * n_sources > 4000000:
        raise ValueError("No eligible sources or network exceeds matrix budget")
    design = (
        eligible.pivot(index="target", columns="source", values="weight")
        .reindex(genes)
        .fillna(0)
    )
    X = np.column_stack((np.ones(len(genes)), design.values))
    if len(genes) <= X.shape[1] or np.linalg.matrix_rank(X) != X.shape[1]:
        raise ValueError(
            "Weighted network MLM is not estimable on this tested universe"
        )
    return eligible, design


def _python_consensus(y, weights):
    """Fit the v2 ULM/MLM/raw WSUM and mirror each sign group before averaging."""
    X = np.column_stack((np.ones(len(y)), weights))
    beta, sse, _, _ = np.linalg.lstsq(X, y, rcond=None)
    if not sse.size or sse[0] <= np.finfo(float).eps * np.sum((y - y.mean()) ** 2):
        raise ValueError("Zero residual variance in the weighted network MLM")
    stderr = np.sqrt(
        sse[0] / (len(y) - X.shape[1]) * np.diag(np.linalg.inv(X.T @ X))[1:]
    )
    mlm = beta[1:] / stderr
    centered = weights - weights.mean(axis=0)
    r = ((y - y.mean()) @ centered) / (
        np.linalg.norm(y - y.mean()) * np.linalg.norm(centered, axis=0)
    )
    r = np.clip(r, -1, 1)
    ulm = r * np.sqrt((len(y) - 2) / ((1 - r + 2.2e-16) * (1 + r + 2.2e-16)))
    scores = np.array([ulm, mlm, y @ weights])
    scaled = scores.copy()
    for row in scaled:
        for mask in (row > 0, row <= 0):
            values = row[mask]
            if np.any(values):
                row[mask] = values / np.std(np.r_[values, -values], ddof=1)
    return scores, scaled.mean(axis=0)


def _package_consensus(y, net, design, tmin):
    from importlib.metadata import version

    import decoupler as dc
    import pandas as pd

    package = version("decoupler")
    if package.split(".")[0] != "2":
        raise ImportError("decoupler_v2_required")
    frame = pd.DataFrame([y], index=["contrast"], columns=design.index)
    matrices = {}
    for name, opts in [
        ("ulm", {}),
        ("mlm", {}),
        ("waggr", {"fun": "wsum", "times": 0}),
    ]:
        score, _ = getattr(dc.mt, name)(frame, net, tmin=tmin, empty=False, **opts)
        matrices["score_" + name] = score.loc[:, design.columns]
    consensus, _ = dc.mt.consensus(matrices)
    return (
        np.vstack([s.values for s in matrices.values()]),
        consensus.loc["contrast"].to_numpy(),
        package,
    )


def _decoupler(paths, spec):
    from scipy.stats import false_discovery_control, norm

    universe, y = _ranked_statistics(paths, spec.rank_basis)
    reference = WeightedNetwork.model_validate_json(
        read_bounded_file(paths["reference"], MAX_REQUEST_BYTES)
    )
    net, design = _weighted_design(reference, universe.genes, spec.min_targets)
    if spec.method == "python_consensus":
        methods, consensus = _python_consensus(y, design.values)
        package = None
    else:
        methods, consensus, package = _package_consensus(
            y, net, design, spec.min_targets
        )
    if not np.isfinite(methods).all() or not np.isfinite(consensus).all():
        raise ValueError("Nonfinite pathway fit")
    p = 2 * norm.sf(np.abs(consensus))
    q = false_discovery_control(p)
    rows = [
        {
            "source": src,
            "score": float(consensus[i]),
            "ulm": float(methods[0, i]),
            "mlm": float(methods[1, i]),
            "wsum": float(methods[2, i]),
            "p_value": float(p[i]),
            "q_value": float(max(p[i], q[i])),
            "tested_members": int(np.count_nonzero(design[src])),
        }
        for i, src in enumerate(design.columns)
    ]
    return (
        {
            "rows": rows,
            "package_version": package,
            "rank_basis": spec.rank_basis,
            "universe": universe.model_dump(mode="json", exclude={"genes", "selected"}),
            "tested_gene_count": len(y),
            "tested_sources": len(rows),
            "excluded_sources": sorted(
                {e.source for e in reference.edges} - set(design.columns)
            ),
            "species": reference.species,
            "reference_version": reference.version,
            "relation": "curated_signed_target_activity_association",
            "probability_scope": "exploratory_normal_consensus_BH_over_sources",
        },
        0,
        0,
    )


class CisLink(FrozenContract):
    region: Identifier
    gene: Identifier


class MotifLink(FrozenContract):
    tf: Identifier
    region: Identifier


class ScenicReference(FrozenContract):
    species: Identifier
    genome_build: Identifier
    version: Identifier
    cistromes: tuple[MotifLink, ...] = Field(min_length=1, max_length=1000000)
    search_space: tuple[CisLink, ...] = Field(min_length=1, max_length=1000000)


def _scenic(paths, spec):
    import pandas as pd

    from devbench.core.scrna_ccc import read_bounded_assay

    rna, atac = (
        read_bounded_assay(paths[p], [spec.donor_key])
        for p in ("expression", "accessibility")
    )
    if not rna.obs_names.equals(atac.obs_names):
        raise ValueError(
            "SCENIC+ requires matched and ordered RNA and ATAC cell identities"
        )
    for assay in (rna, atac):
        if spec.donor_key not in assay.obs or assay.obs[spec.donor_key].isna().any():
            raise ValueError("SCENIC+ paired donor identities missing")
    if rna.obs[spec.donor_key].tolist() != atac.obs[spec.donor_key].tolist():
        raise ValueError("SCENIC+ paired donor identities differ")
    ref = ScenicReference.model_validate_json(
        read_bounded_file(paths["reference"], MAX_REQUEST_BYTES)
    )
    motif = pd.DataFrame([x.model_dump() for x in ref.cistromes])
    space = pd.DataFrame([{"Name": x.region, "Gene": x.gene} for x in ref.search_space])
    if (
        motif.duplicated().any()
        or space.duplicated().any()
        or not set(motif.tf) <= set(rna.var_names)
        or not set(motif.region) | set(space.Name) <= set(atac.var_names)
        or not set(space.Gene) <= set(rna.var_names)
        or motif.tf.nunique() * motif.region.nunique() > 4000000
    ):
        raise ValueError(
            "SCENIC+ reference duplicated, oversized, or misaligned with assay axes"
        )
    interpreter = Path("/opt/scenic/bin/python")
    if not interpreter.is_file():
        raise ImportError("scenicplus_interpreter_unavailable", name="scenicplus")
    with tempfile.TemporaryDirectory() as scratch:
        tmp = Path(scratch).resolve()
        # NPY avoids serializing cell IDs into logs and type changes in CSV round-trips.
        np.save(tmp / "rna.npy", rna.to_df().to_numpy(), allow_pickle=False)
        np.save(tmp / "atac.npy", atac.to_df().to_numpy(), allow_pickle=False)
        payload = {
            "genes": list(rna.var_names),
            "regions": list(atac.var_names),
            "motifs": motif.to_dict("records"),
            "space": space.to_dict("records"),
            "parameters": spec.model_dump(mode="json"),
        }
        (tmp / "request.json").write_bytes(contract_json_bytes(payload))
        subprocess.run(
            [
                str(interpreter),
                "-I",
                str(Path(__file__).with_name("scenicplus_driver.py")),
                scratch,
            ],
            cwd=tmp,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=3600,
        )
        fit = read_bounded_json(tmp / "fit.json", MAX_RESULT_BYTES)
    rows = fit["rows"]
    return (
        {
            "rows": rows,
            "package_version": fit["package_version"],
            "species": ref.species,
            "genome_build": ref.genome_build,
            "reference_version": ref.version,
            "relation": "motif_supported_enhancer_gene_association",
            "direct_binding_established": False,
        },
        rna.n_obs,
        rna.obs[spec.donor_key].nunique(),
    )


def run_m2(op, paths, params, outputs, *, epistemic_purpose):
    from rna_kernels.m2_contract import write_wave4_outputs

    if epistemic_purpose == "confirmatory":
        raise ValueError("Wave-four pathways require exploratory or benchmark scope")
    spec = PARAMETERS[op].model_validate(params)
    is_decoupler = op == "rna_decoupler_consensus"
    method = spec.method if is_decoupler else "SCENIC+"
    columns = (
        ["source", "score", "q_value"]
        if is_decoupler
        else ["tf", "region", "gene", "score"]
    )
    sample_count = donor_count = 0
    try:
        fit, sample_count, donor_count = (_decoupler if is_decoupler else _scenic)(
            paths, spec
        )
        status = "completed" if fit["rows"] else "no_estimable_results"
    except ImportError as error:
        fit, status = (
            {"rows": [], "reason": f"package_unavailable:{error.name or method}"},
            "unavailable",
        )
    result = {
        **fit,
        "method": method,
        "evidence_relation": "curated_tf_target"
        if is_decoupler
        else "enhancer_linked_grn",
        "status": status,
        "epistemic_purpose": epistemic_purpose,
        "causal": False,
    }
    sidecar = {
        "columns": columns,
        "rows": [[r[k] for k in columns] for r in result["rows"][:4096]],
        "sample_count": int(sample_count),
        "donor_count": int(donor_count),
        "axis_labels": {
            "x": "Regulatory source",
            "y": "Consensus activity" if is_decoupler else "Region-gene importance",
        },
        "transformations": [spec.rank_basis, "sign-stratified mirrored z-score mean"]
        if is_decoupler
        else ["SCENIC+ eRegulon leading edges"],
    }
    return write_wave4_outputs(
        op, paths, spec.model_dump(mode="json"), outputs, result, sidecar
    )


if __name__ == "__main__":
    raise SystemExit(main())
