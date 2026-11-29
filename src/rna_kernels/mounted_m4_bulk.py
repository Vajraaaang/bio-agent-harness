"""Isolated M4 solver entry point. Original and projected input bytes stay bound."""

from __future__ import annotations

import csv
import gzip
import json
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import h5py
import pyarrow.parquet as pq

from devbench.core._files import hash_bounded_file, read_bounded_json
from devbench.core._hashing import contract_json_bytes
from devbench.core.bulk_deconvolution import (
    BulkDeconvolutionSpec,
    fit_bulk_deconvolution,
)
from devbench.core.bulk_dtu import BulkDTUSpec, fit_bulk_dtu
from devbench.core.phenotype_prediction import (
    PhenotypePredictionSpec,
    fit_phenotype_prediction,
)

LIMIT = 512 << 20
PORT = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,126}")
MODELS = {
    "bulk_dtu": BulkDTUSpec,
    "bulk_deconvolution": BulkDeconvolutionSpec,
    "phenotype_prediction": PhenotypePredictionSpec,
}


def _matrix_rows(path, sample_rows):
    from devharness_core.storage import ChunkedExpressionStore

    with ChunkedExpressionStore(path) as store:
        if sample_rows:
            yield ["sample_id", *store.gene_names]
            # Keep only one observation's selected values in memory.
            for i, name in enumerate(store.sample_names):
                yield [name, *store.get_chunk(slice(None), [i])[:, 0]]
        else:
            chromosome = _chromosome(path)
            yield [
                "gene_id",
                *(["chromosome"] if chromosome is not None else []),
                *store.sample_names,
            ]
            for names, block in store.iter_gene_chunks(128):
                for key, values in zip(names, block, strict=True):
                    yield [
                        key,
                        *([chromosome[key]] if chromosome is not None else []),
                        *values,
                    ]


def _chromosome(path):
    from anndata.io import read_elem

    from devbench.core.hdf5_custody import validate_hdf5_tree

    with h5py.File(path, "r") as h5:
        group = h5["var"]
        if "chromosome" not in group:
            return None
        validate_hdf5_tree(group, max_materialized_bytes=32 << 20)
        frame = read_elem(group)
        return frame["chromosome"].to_dict()


def _table_rows(path, fmt, compressed):
    if fmt == "parquet":
        with path.open("rb") as stream:
            table = pq.ParquetFile(stream, arrow_extensions_enabled=False)
            yield table.schema_arrow.names
            for batch in table.iter_batches(batch_size=128):
                yield from zip(*(col.to_pylist() for col in batch.columns), strict=True)
    else:
        opener = gzip.open if compressed else open
        with opener(path, "rt", newline="", encoding="utf-8-sig") as stream:
            yield from csv.reader(stream, delimiter="\t" if fmt == "tsv" else ",")


def _transpose(root, port, target, header, rows):
    # Transpose the native feature table on disk to preserve exact count tokens.
    import sqlite3

    if header[0] not in {
        "transcript_id",
        "exon_id",
        "feature_id",
        "gene_id",
        "gene",
    }:
        raise ValueError("unknown_feature_axis")
    db = sqlite3.connect(root / (port + ".sqlite"))
    try:
        db.execute(
            "CREATE TABLE t (s INTEGER, g INTEGER, v TEXT, "
            "PRIMARY KEY(s,g)) WITHOUT ROWID"
        )
        names = []
        for g, row in enumerate(rows):
            if len(row) != len(header) or (g + 1) * len(header) > LIMIT // 8:
                raise ValueError("matrix_shape_or_quota")
            names.append(row[0])
            db.executemany(
                "INSERT INTO t VALUES (?,?,?)",
                ((i, g, v) for i, v in enumerate(row[1:])),
            )
        with target.open("x", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(["sample_id", *names])
            for i, name in enumerate(header[1:]):
                writer.writerow(
                    [
                        name,
                        *(
                            v
                            for (v,) in db.execute(
                                "SELECT v FROM t WHERE s=? ORDER BY g", (i,)
                            )
                        ),
                    ]
                )
                if out.tell() > LIMIT:
                    raise ValueError("projection_quota")
    finally:
        db.close()


def _project(root, path, port, desc, sample_rows):
    fmt = desc["format"]
    if fmt == "h5ad":
        from devbench.core.hdf5_custody import validate_hdf5_tree

        with h5py.File(path, "r") as h5:
            validate_hdf5_tree(h5)
        rows = iter(_matrix_rows(path, sample_rows))
    else:
        rows = iter(_table_rows(path, fmt, desc["gzip"]))
    header = next(rows, [])
    target = root / (port + ".csv")
    if sample_rows and header and header[0] != "sample_id":
        _transpose(root, port, target, header, rows)
    else:
        with target.open("x", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(header)
            for row in rows:
                if len(row) != len(header):
                    raise ValueError("matrix_shape_or_quota")
                writer.writerow(row)
                if out.tell() > LIMIT:
                    raise ValueError("projection_quota")
    return target


def _bound(inputs, request):
    paths = {}
    for port, desc in request["inputs"].items():
        if not PORT.fullmatch(port):
            raise ValueError("invalid_mounted_port")
        name = port + "." + desc["format"]
        if not PORT.fullmatch(name):
            raise ValueError("invalid_mounted_format")
        path = inputs / name
        if hash_bounded_file(path, LIMIT) != desc["sha256"]:
            raise ValueError("mounted_input_digest_mismatch")
        paths[port] = path
    if set(inputs.iterdir()) != {*paths.values(), inputs / "request.json"}:
        raise ValueError("unexpected_input_inventory")
    return paths


def _fit(request, paths, tmp):
    op = request["operation"]
    params = dict(request["parameters"])
    if op == "bulk_dtu" and params.get("evaluation_layout"):
        from rna_kernels.m4_dtu_panel import fit_panel

        return fit_panel(paths["panel"], tmp, params, request["image_id"])
    converted = {}
    for port, path in paths.items():
        desc = request["inputs"][port]
        converted[port] = (
            path
            if desc["format"] == "json"
            else _project(tmp, path, port, desc, port in {"counts", "external_counts"})
        )
        params[port + "_sha256"] = hash_bounded_file(converted[port], LIMIT)
    if op == "bulk_dtu":
        engine = params.pop("engine")
        return fit_bulk_dtu(
            converted["counts"],
            converted["metadata"],
            converted["mapping"],
            BulkDTUSpec.model_validate_json(contract_json_bytes(params)),
            effective_lengths_path=converted.get("effective_lengths"),
            engine=engine,
            image_id=request["image_id"],
            mounted=True,
        )
    if op == "bulk_deconvolution":
        return fit_bulk_deconvolution(
            converted["bulk"],
            converted["reference"],
            converted["metadata"],
            BulkDeconvolutionSpec.model_validate_json(contract_json_bytes(params)),
        )
    return fit_phenotype_prediction(
        converted["counts"],
        converted["metadata"],
        PhenotypePredictionSpec.model_validate_json(contract_json_bytes(params)),
        independent_evaluation_partition=converted.get(
            "independent_evaluation_partition"
        ),
        external_counts_path=converted.get("external_counts"),
        external_metadata_path=converted.get("external_metadata"),
    )


def run_mounted_m4(inputs, outputs, request_sha):
    request_path = inputs / "request.json"
    if hash_bounded_file(request_path, 1 << 20) != request_sha or any(
        outputs.iterdir()
    ):
        raise ValueError("invalid_mounted_request")
    request = read_bounded_json(request_path, 1 << 20)
    paths = _bound(inputs, request)
    if request["operation"] == "bulk_splicing":
        from rna_kernels.bulk_splicing import run_splicing

        result = run_splicing(
            **request["parameters"],
            paths=paths,
            expected_sha256={p: d["sha256"] for p, d in request["inputs"].items()},
            image_id=request["image_id"],
            output_dir=outputs,
            mounted=True,
        )
    elif request["operation"] in MODELS:
        with TemporaryDirectory() as tmp:
            result = _fit(request, paths, Path(tmp))
    else:
        raise ValueError("unknown_m4_worker")
    (outputs / "result.json").write_bytes(contract_json_bytes(result))
    summary = {
        "status": "completed",
        "request_sha256": request_sha,
        "output_sha256": {
            "result.json": hash_bounded_file(outputs / "result.json", LIMIT)
        },
    }
    (outputs / "summary.json").write_text(json.dumps(summary, allow_nan=False))
    return summary


if __name__ == "__main__":
    run_mounted_m4(Path("/inputs"), Path("/outputs"), sys.argv[1])
