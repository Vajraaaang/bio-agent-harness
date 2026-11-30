"""Admission, isolated dispatch and host readback for the six M4 bulk kernels."""

from __future__ import annotations

import math
import shutil
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from devbench.core._files import hash_bounded_file, read_bounded_json
from devbench.core._hashing import canonical_sha256, contract_json_bytes
from devbench.engine.m4_images import BULK_PLATFORMS, UPSTREAM, installed_pins
from devbench.engine.workflow_operations import OperationBlocked
from rna_kernels.bulk_dtu_mounted import ENGINES
from rna_kernels.mounted_m4_bulk import LIMIT, MODELS, PORT

from ._sources import pinned_file
from .schemas import OBJECT, array, enum, obj

COUNTS = "count_1_raw_counts"
RAW = "raw_reads_or_droplets"
META = "metadata_only"
REF = "reference_only"
NORM = "size_factor_normalized"
SUMMARY = "derived_summary"
NAMES = {*MODELS, "bulk_splicing", *UPSTREAM}


def _model_schema(name):
    schema = MODELS[name].model_json_schema()
    props = schema["properties"]
    # The daemon derives digests from the reviewed artifacts, then binds any
    # format conversion to the original source in the mounted replay receipt.
    for key in list(props):
        if key.endswith("_sha256"):
            del props[key]
    schema["required"] = [k for k in schema.get("required", []) if k in props]
    if name == "bulk_dtu":
        props["engine"] = enum(*ENGINES)
        schema["required"].append("engine")
        panel = obj(
            {
                "engine": enum(*ENGINES),
                "evaluation_layout": enum("synthetic_dtu_donor_columns"),
                "target_ofdr": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "exclusiveMaximum": 1,
                },
            },
            ("engine", "evaluation_layout"),
        )
        definitions = schema.pop("$defs", {})
        return {"oneOf": [schema, panel], "$defs": definitions}
    return schema


def m4_kernels(bulk, cell):
    from .registry import Kernel

    images = frozenset(BULK_PLATFORMS)
    entries = {
        name: Kernel((axis,), reps, _model_schema(name), images, bulk)
        for name, axis, reps in (
            ("bulk_dtu", "B4", (COUNTS, META, REF)),
            ("bulk_deconvolution", "B3", (COUNTS, META)),
            ("phenotype_prediction", "B12", (COUNTS, META)),
        )
    }
    splice = obj(
        {
            "method": enum("leafcutter", "majiq_v2"),
            "measurement": enum("junction_counts", "majiq_build"),
        }
    )
    splice["description"] = (
        "LeafCutter uses a reviewed image with native junction counts. MAJIQ v2 "
        "requires an operator-provided licensed image and verified per-donor builds."
    )
    entries["bulk_splicing"] = Kernel(
        ("B4",), (RAW, META), splice, images | installed_pins("majiq_v2"), bulk
    )
    for name in UPSTREAM:
        routes = ("salmon",) if name == "nfcore_rnaseq" else ("starsolo", "alevin-fry")
        schema = obj(
            {
                "route": enum(*routes),
                "inventory": OBJECT,
                "samples": array(OBJECT, 64, 1),
                "resources": OBJECT,
            }
        )
        entries[name] = Kernel(
            ("A0",),
            (RAW, REF),
            schema,
            installed_pins(name),
            bulk if name == "nfcore_rnaseq" else cell,
        )
    return entries


def _source(record):
    detail, ref = record["detail"], record["ref"]
    return (
        detail.get("source_format", ref["format"]),
        detail.get("source_sha256", ref["sha256"]),
    )


def _upstream(name, bindings, params):
    from devbench.analysis.nfcore_upstream import freeze_upstream_plan

    inputs = {}
    samples = params["samples"]
    reads = {s[p] for s in samples for p in ("fastq_1", "fastq_2")}
    for port, record in bindings.items():
        fmt, sha = _source(record)
        rep = record["ref"]["representation_class"]
        if port in reads and (rep != RAW or fmt not in {"fastq", "fq"}):
            raise OperationBlocked("scientific_refusal")
        if port not in reads and rep not in {REF, META, RAW}:
            raise OperationBlocked("scientific_refusal")
        size = (record["detail"].get("manifest") or {}).get(
            "source_size_bytes", record["ref"]["size_bytes"]
        )
        inputs[port] = {"sha256": sha, "size_bytes": size}
    return freeze_upstream_plan(workflow=UPSTREAM[name], inputs=inputs, **params)


def _port(record, rep, formats):
    if (
        record["ref"]["representation_class"] != rep
        or _source(record)[0] not in formats
    ):
        raise OperationBlocked("scientific_refusal")
    if rep == COUNTS and record["detail"].get("count_1_verified") is not True:
        raise OperationBlocked("scientific_refusal")


def splice_measurements_present(records):
    return any(
        r["ref"]["representation_class"] == RAW
        and r["detail"].get("splicing_measurement")
        in {"junction_counts", "majiq_build"}
        for r in records
    )


def _splicing(bindings, params):
    method = params["method"]
    required = "junction_counts" if method == "leafcutter" else "majiq_build"
    if method == "majiq_v2":
        if "splicegraph" not in bindings:
            raise OperationBlocked("missing_splicing_measurements")
        _port(bindings["splicegraph"], REF, {"sql"})
    ports = set(bindings) - (
        {"metadata", "splicegraph"} if method == "majiq_v2" else {"metadata"}
    )
    if not ports or required != params["measurement"]:
        raise OperationBlocked("missing_splicing_measurements")
    if method == "leafcutter" and ports != {"junction_counts"}:
        raise OperationBlocked("missing_splicing_measurements")
    if method == "majiq_v2" and any(not p.startswith("build_") for p in ports):
        raise OperationBlocked("missing_splicing_measurements")
    for p in ports:
        if bindings[p]["detail"].get("splicing_measurement") != required:
            raise OperationBlocked("missing_splicing_measurements")
        _port(
            bindings[p], RAW, {"counts", "tsv"} if method == "leafcutter" else {"majiq"}
        )
    if "metadata" not in bindings:
        raise OperationBlocked("awaiting_information")
    _port(bindings["metadata"], META, {"csv"})


def dtu_uses_scaled_tpm(name, params, bindings):
    if name != "bulk_dtu":
        return False
    scaled = params.get("count_scale") == "scaledTPM"
    if params.get("engine") != "python_beta_binomial_ql" and (
        scaled or "effective_lengths" in bindings
    ):
        raise OperationBlocked("scientific_refusal")
    return scaled


def validate_m4(name, bindings, params, purpose):
    if purpose == "confirmatory":
        raise OperationBlocked("scientific_refusal")
    if any(not PORT.fullmatch(p) for p in bindings):
        raise OperationBlocked("invalid_request")
    if name in UPSTREAM:
        _upstream(name, bindings, params)
        return
    if name == "bulk_splicing":
        _splicing(bindings, params)
        return
    dtu_uses_scaled_tpm(name, params, bindings)
    if name == "bulk_dtu" and params.get("evaluation_layout"):
        if (
            purpose != "method_benchmark"
            or set(bindings) != {"panel"}
            or bindings["panel"]["classification"] != "synthetic"
        ):
            raise OperationBlocked("scientific_refusal")
        _port(bindings["panel"], META, {"csv"})
        return
    required, optional = {
        "bulk_dtu": ({"counts", "metadata", "mapping"}, {"effective_lengths"}),
        "bulk_deconvolution": ({"bulk", "metadata", "reference"}, set()),
        "phenotype_prediction": (
            {"counts", "metadata"},
            {
                "external_counts",
                "external_metadata",
            },
        ),
    }[name]
    if not required <= bindings.keys() <= required | optional:
        raise OperationBlocked("awaiting_information")
    external = {"external_counts", "external_metadata"} & bindings.keys()
    if external and len(external) != 2:
        raise OperationBlocked("awaiting_information")
    for port, record in bindings.items():
        _solver_port(name, port, record, params)
    # Validate cross-field constraints before spending a run slot.
    options = {k: v for k, v in params.items() if k != "engine"}
    MODELS[name].model_validate_json(
        contract_json_bytes(
            {**options, **{p + "_sha256": _source(r)[1] for p, r in bindings.items()}}
        )
    )


def _solver_port(name, port, record, params):
    tables = {"csv", "tsv", "parquet"}
    if port in {"metadata", "external_metadata"}:
        _port(record, META, tables)
    elif port in {"mapping", "effective_lengths"}:
        _port(record, REF, tables)
    else:
        normalized = (port == "bulk" and params["bulk_measurement"] == "cpm") or (
            name == "bulk_dtu" and params.get("count_scale") == "scaledTPM"
        )
        _port(record, NORM if normalized else COUNTS, tables | {"h5ad"})
    if name == "phenotype_prediction":
        role = record["detail"].get("input", {}).get("investigation_role")
        if record.get("producer_step_id"):
            role = record["detail"].get("derived_investigation_role")
        expected = (
            "external_replication_cohort"
            if port.startswith("external_")
            else "primary_cohort"
        )
        if role != expected:
            raise OperationBlocked("input_scope_violation")


def _stage(stage, bindings, upstream):
    from devbench.analysis.nfcore_upstream import MAX_READ

    limit = MAX_READ if upstream else LIMIT
    sources = {}
    for port, record in bindings.items():
        fmt, sha = _source(record)
        path = Path(record["path"])
        name = port if upstream else port + "." + fmt
        if not PORT.fullmatch(name):
            raise OperationBlocked("input_scope_violation")
        with pinned_file(path, math.inf, expected=sha) as (stream, _, size):
            if size > limit:
                raise OperationBlocked("resource_quota_exceeded")
            with (stage / "inputs" / name).open("xb") as dest:
                shutil.copyfileobj(stream, dest, 1 << 20)
        sources[port] = {"format": fmt, "sha256": sha, "gzip": path.suffix == ".gz"}
    return sources


def _file(path, fmt="json", rep=SUMMARY, kind="table"):
    return {"path": path, "format": fmt, "kind": kind, "representation_class": rep}


def _archive(paths, dest):
    with ZipFile(dest, "x", compression=ZIP_STORED) as archive:
        for path in paths:
            with (
                path.open("rb") as source,
                archive.open(ZipInfo(path.name), "w") as sink,
            ):
                shutil.copyfileobj(source, sink, 1 << 20)
    return _file(dest, "zip", SUMMARY, "replay_package")


def _solver_result(out, sha, request, directory):
    summary = read_bounded_json(out / "summary.json", 65536)
    result = read_bounded_json(out / "result.json", LIMIT)
    if (
        summary
        != {
            "status": "completed",
            "request_sha256": sha,
            "output_sha256": {
                "result.json": hash_bounded_file(out / "result.json", LIMIT)
            },
        }
        or result.get("clinical_release_allowed") is not False
        or result["receipt_sha256"]
        != canonical_sha256({k: v for k, v in result.items() if k != "receipt_sha256"})
    ):
        raise OperationBlocked("plan_identity_mismatch")
    files = {}
    names = {"summary.json", "result.json"}
    if request["operation"] == "bulk_splicing":
        if result["status"] != "completed":
            raise OperationBlocked(
                "runtime_prerequisite_missing"
                if result["status"] == "unavailable"
                else "scientific_refusal"
            )
        hashes = result["output_sha256s"]
        folder = out / ("splicing-" + canonical_sha256(hashes))
        if folder.is_symlink() or {p.name for p in folder.iterdir()} != set(hashes):
            raise OperationBlocked("plan_identity_mismatch")
        for p in folder.iterdir():
            if hash_bounded_file(p, LIMIT) != hashes[p.name]:
                raise OperationBlocked("plan_identity_mismatch")
        names.add(folder.name)
        files["native_results"] = _archive(
            sorted(folder.iterdir()), directory / "native.zip"
        )
    if names != {p.name for p in out.iterdir()}:
        raise OperationBlocked("plan_identity_mismatch")
    return _publish_solver(result, sha, request, directory, files)


def _projection_lineage(result, request):
    operations = {
        "bulk_deconvolution": "bulk-deconvolution",
        "phenotype_prediction": "phenotype-prediction",
        "bulk_dtu": "bulk-dtu",
    }
    name = request["operation"]
    if name == "bulk_splicing" or request["parameters"].get("evaluation_layout"):
        return {}
    parameters = dict(request["parameters"])
    parameters.pop("engine", None)
    default = f"devbench.{operations[name]}/1"
    fmt = parameters.get("format", default)
    spec = result["specification"]
    if (
        result["format"] != fmt.replace("/", "-result/")
        or spec["format"] != fmt
        or result["specification_sha256"] != canonical_sha256(spec)
    ):
        raise OperationBlocked("plan_identity_mismatch")
    projection = {}
    for port, source in request["inputs"].items():
        field = (
            "reference_metadata"
            if name == "bulk_deconvolution" and port == "metadata"
            else port
        )
        projected = result["input_sha256s"][field]
        if projected != spec[port + "_sha256"]:
            raise OperationBlocked("plan_identity_mismatch")
        projection[port] = {
            "source_sha256": source["sha256"],
            "solver_csv_sha256": projected,
        }
    expected = MODELS[name].model_validate_json(
        contract_json_bytes(
            {
                **parameters,
                **{
                    key + "_sha256": item["solver_csv_sha256"]
                    for key, item in projection.items()
                },
            }
        )
    )
    if spec != expected.model_dump(mode="json"):
        raise OperationBlocked("plan_identity_mismatch")
    return projection


def _publish_solver(result, sha, request, directory, files):
    projection = _projection_lineage(result, request)
    # Keep native solver custody alongside the reviewed source bindings.
    (directory / "result.json").write_bytes(contract_json_bytes(result))
    files["result"] = _file(directory / "result.json")
    replay = {
        "request": request,
        "request_sha256": sha,
        "solver_receipt_sha256": result["receipt_sha256"],
        "input_projection": projection,
    }
    (directory / "replay.json").write_bytes(contract_json_bytes(replay))
    files["replay"] = _file(directory / "replay.json")
    if result.get("format") == "devbench.e4-dtu-calls/1":
        (directory / "predictions.json").write_bytes(
            contract_json_bytes(result["predictions"])
        )
        files["predictions"] = _file(directory / "predictions.json")
    if side := result.get("calibration_sidecar"):
        (directory / "calibration.json").write_bytes(contract_json_bytes(side))
        files["calibration"] = _file(directory / "calibration.json")
    return files


def execute_m4(jobs, rid, plan, bindings, directory, stage, image):
    from .registry_execution import _dispatch

    kernel = plan["kernel"]
    name, params = kernel["kernel_id"], kernel["parameters"]
    validate_m4(name, bindings, params, plan["epistemic_purpose"])
    sources = _stage(stage, bindings, name in UPSTREAM)
    module = "rna_kernels.mounted_m4_bulk"
    profile = None
    if name in UPSTREAM:
        upstream = _upstream(name, bindings, params)
        from devbench.analysis.nfcore_upstream import verify_installed_upstream

        if upstream["inventory"]["image_id"] != image:
            raise OperationBlocked("plan_identity_mismatch")
        verify_installed_upstream(upstream["inventory"])
        request = {"plan": upstream}
        module = "devbench.analysis.nfcore_upstream"
        res = upstream["resources"]
        profile = {
            "memory_mb": res["memory_mb"],
            "cpus": res["cpu"],
            "timeout_sec": res["timeout_seconds"],
            "pids_limit": res["pids"],
            "scratch_mb": max(1, res["scratch_bytes"] // (1 << 20)),
        }
    else:
        request = {
            "operation": name,
            "parameters": params,
            "inputs": sources,
            "image_id": image,
        }
    sha = _dispatch(
        jobs,
        rid,
        plan,
        stage,
        contract_json_bytes(request),
        module,
        image,
        profile=profile,
    )
    out = stage / "outputs"
    files = (
        _publish_upstream(request["plan"], out, sha, directory, bindings)
        if name in UPSTREAM
        else _solver_result(out, sha, request, directory)
    )
    limits = ["Execution evidence only. Clinical release is disabled."]
    from .kernel_figures import emit_kernel_figure_artifacts

    files, tables = emit_kernel_figure_artifacts(
        name,
        directory,
        files,
        run_id=rid,
        metrics={"output_artifacts": len(files)},
        plan=plan,
        limitations=limits,
    )
    return {
        "files": files,
        "metrics": {"output_artifacts": len(files)},
        "tables": tables,
        "limitations": limits,
    }


def _read_roles(samples, bindings):
    if not bindings:
        return {}
    roles = {
        bindings[row[mate]]["detail"].get("input", {}).get("investigation_role")
        for row in samples
        for mate in ("fastq_1", "fastq_2")
    }
    if len(roles) == 1 and roles <= {"primary_cohort", "external_replication_cohort"}:
        return {"derived_investigation_role": roles.pop()}
    return {}


def _publish_upstream(plan, out, sha, directory, bindings=None):
    from devbench.analysis.nfcore_upstream import verify_upstream_outputs

    receipt = verify_upstream_outputs(plan, out, request_sha256=sha)
    files = {"evidence": _archive(sorted(out.iterdir()), directory / "execution.zip")}
    shutil.copyfile(out / "summary.json", directory / "custody.json")
    files["custody"] = _file(directory / "custody.json")
    if plan["route"] == "salmon":
        for port, name, rep in (
            ("counts", "raw-counts.tsv", COUNTS),
            ("estimated_counts", "counts.tsv", SUMMARY),
            ("effective_lengths", "effective-lengths.tsv", REF),
        ):
            shutil.copyfile(out / name, directory / name)
            files[port] = _file(
                directory / name,
                "tsv",
                rep,
                "expression_matrix" if rep == COUNTS else "table",
            )
        files["counts"]["upstream_lineage"] = {
            "count_1_verified": True,
            **_read_roles(plan["samples"], bindings),
        }
        conflicts = sorted(
            {
                entry["sample"]
                for entry in receipt["forensics"]
                if entry["result"]["status"] == "conflict_halted"
            }
        )
        if conflicts:
            files["custody"]["upstream_conflicts"] = {
                key: plan["inputs"][key]["sha256"]
                for row in plan["samples"]
                if row["sample"] in conflicts
                for key in (row["fastq_1"], row["fastq_2"])
            }
    else:
        for i, capture in enumerate(receipt["custody"]["captures"]):
            for tier, prefix in (
                ("R0", "raw_path_prefix"),
                ("R1", "filtered_path_prefix"),
            ):
                path = directory / f"capture-{i}-{tier}.h5ad"
                _capture(out, capture[prefix], path, capture["sample"])
                files[f"capture_{i}_{tier}"] = {
                    **_file(
                        path,
                        "h5ad",
                        RAW if tier == "R0" else COUNTS,
                        "expression_matrix",
                    ),
                    "upstream_lineage": {
                        **_read_roles([plan["samples"][i]], bindings),
                        "raw_unfiltered_declared": tier == "R0",
                        "count_1_verified": tier == "R1",
                    },
                }
    return files


def _capture(out, prefix, path, capture):
    import anndata as ad
    import pandas as pd
    from scipy.io import mmread

    def axis(name):
        return [
            s.split("\t")[0] for s in (out / (prefix + name)).read_text().splitlines()
        ]

    matrix = mmread(out / (prefix + "matrix.mtx"), spmatrix=True).T
    genes = pd.DataFrame(index=axis("features.tsv"))
    packed = out / (prefix + "barcodes.tsv.gz")
    if packed.exists():
        _write_packed_capture(path, capture, matrix, genes, packed)
    else:
        obs = pd.DataFrame(index=axis("barcodes.tsv"))
        obs["capture_id"] = capture
        ad.AnnData(matrix.tocsr(), obs=obs, var=genes).write_h5ad(path)


def _write_packed_capture(path, capture, matrix, genes, packed):
    import anndata as ad
    import h5py
    import numpy as np
    import pandas as pd
    from scipy.sparse import csc_matrix

    from devbench.analysis.nfcore_upstream import TENX_V3, _packed_barcode_chunks

    cells, features = matrix.shape
    if cells != TENX_V3["barcode_count"] or features != len(genes):
        raise ValueError("Raw matrix does not cover the full pinned barcode axis")
    empty = pd.DataFrame(
        {"capture_id": pd.Categorical([], categories=[capture])},
        index=pd.Index([], dtype=str),
    )
    # Keep pointers on the short feature axis. A 6.8M-row dense index must
    # never be materialized as a DataFrame or variable-length string dataset.
    ad.AnnData(csc_matrix((0, features)), obs=empty, var=genes).write_h5ad(path)
    with h5py.File(path, "r+") as h5:
        del h5["X"]
        ad.io.write_elem(
            h5, "X", matrix.tocsc(), dataset_kwargs={"compression": "gzip"}
        )
        obs = h5["obs"]
        del obs["_index"]
        idx = obs.create_dataset(
            "_index", (cells,), dtype="S16", compression="gzip", shuffle=True
        )
        idx.attrs.update({"encoding-type": "string-array", "encoding-version": "0.2.0"})
        group = obs["capture_id"]
        del group["codes"]
        codes = group.create_dataset(
            "codes", (cells,), dtype="int8", compression="gzip", fillvalue=0
        )
        codes.attrs.update({"encoding-type": "array", "encoding-version": "0.2.0"})
        offset = 0
        for block in _packed_barcode_chunks(packed):
            barcodes = np.frombuffer(block, dtype="S17").astype("S16")
            idx[offset : offset + len(barcodes)] = barcodes
            offset += len(barcodes)


def admit_m4_plan(plan, kernel, bound):
    name = kernel.get("kernel_id")
    purpose = plan["epistemic_purpose"]
    if name in NAMES:
        for variant in (plan.get("sweep_spec") or {}).get("parameter_sets", [{}]):
            resolved = {**kernel["parameters"], **variant}
            if resolved.get("evaluation_layout") and not (
                plan.get("aim_id")
                and (plan.get("benchmark_protocol") or plan.get("basis_uses"))
            ):
                raise OperationBlocked("scientific_refusal")
            validate_m4(name, bound, resolved, purpose)
            if name in UPSTREAM:
                res = resolved["resources"]
                expected = {
                    "cpus": res["cpu"],
                    "memory_mb": res["memory_mb"],
                    "timeout_sec": res["timeout_seconds"],
                }
                if any(
                    (plan.get("resource_override") or {}).get(k) != v
                    for k, v in expected.items()
                ):
                    raise OperationBlocked("resource_quota_exceeded")
        return True
    return False


def discovery_details(name, profile):
    if name in UPSTREAM:
        profile.update(max_cpus=16, max_memory_mb=65536)
        return {
            "supports_plot_sidecar": True,
            "output_representations": [COUNTS, RAW, SUMMARY]
            if name == "nfcore_scrnaseq"
            else [COUNTS, REF, SUMMARY],
        }
    if name in {"bulk_dtu", "bulk_deconvolution"}:
        return {
            "supports_plot_sidecar": True,
            "optional_representations": [NORM],
            "output_representations": [SUMMARY],
        }
    return (
        {"supports_plot_sidecar": True, "output_representations": [SUMMARY]}
        if name in NAMES
        else {}
    )
