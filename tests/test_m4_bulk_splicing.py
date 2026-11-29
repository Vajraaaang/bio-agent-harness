"""Native splice measurement, command and evidence-boundary regressions."""

import gzip
import hashlib
import sqlite3
import subprocess

import numpy as np
import pytest

from rna_kernels.bulk_splicing import _validate_majiq_build, run_splicing

PIN = "sha256:" + "a" * 64


def hashes(paths):
    return {k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in paths.items()}


def inputs(tmp_path, *, duplicate=False):
    metadata = tmp_path / "metadata.csv"
    ids = [f"s{i}" for i in range(10)]
    metadata.write_text(
        "sample_id,donor_id,condition\n"
        + "".join(
            f"{s},{'x' if duplicate else s},{'a' if i < 5 else 'b'}\n"
            for i, s in enumerate(ids)
        )
    )
    junctions = tmp_path / "j.gz"
    lines = [
        "intron " + " ".join(ids),
        "chr1:1:3:clu1 " + " ".join(["6"] * 10),
        "chr1:1:5:clu1 " + " ".join(["9"] * 10),
    ]
    junctions.write_bytes(gzip.compress(("\n".join(lines) + "\n").encode()))
    return {"metadata": metadata, "junction_counts": junctions}


@pytest.mark.parametrize("method", ["leafcutter", "majiq_v2"])
def test_gene_only_refusal_before_runtime(tmp_path, method):
    result = run_splicing(
        method, "gene_counts", {}, {}, image_id=None, output_dir=tmp_path
    )
    assert result["reason"] == "missing_splicing_measurements"
    assert result["clinical_release_allowed"] is False and not list(tmp_path.iterdir())


def test_measurement_digest_and_independent_donors_required(tmp_path):
    p = inputs(tmp_path, duplicate=True)
    with pytest.raises(ValueError, match="independent_donor"):
        run_splicing(
            "leafcutter",
            "junction_counts",
            p,
            hashes(p),
            image_id=PIN,
            output_dir=tmp_path,
        )
    p = inputs(tmp_path)
    bad = {**hashes(p), "junction_counts": "0" * 64}
    with pytest.raises(ValueError, match="hash mismatch"):
        run_splicing(
            "leafcutter", "junction_counts", p, bad, image_id=PIN, output_dir=tmp_path
        )


@pytest.mark.parametrize("suffix", [".tsv", ".counts", ".counts.gz"])
def test_leaf_output_binds_verified_counts_and_rejects_unmapped_events(
    tmp_path, monkeypatch, suffix
):
    from pathlib import Path

    p = inputs(tmp_path)
    original = gzip.decompress(p["junction_counts"].read_bytes())
    source = tmp_path / ("junctions" + suffix)
    source.write_bytes(
        gzip.compress(original, mtime=11) if suffix.endswith(".gz") else original
    )
    p["junction_counts"] = source

    def execute(cmd, **kwargs):
        if cmd[1] == "-c":
            return subprocess.CompletedProcess(cmd, 0, b"2.0.3\n", b"")
        assert cmd[2].endswith("leafcutter_ds") and cmd[-4:-2] == ["-p", "1"]
        with gzip.open(cmd[3], "rb") as stream:
            assert stream.read() == original
        prefix = Path(cmd[-1])
        prefix.with_name("leaf_cluster_significance.txt").write_text(
            "cluster\tstatus\tp\tp.adjust\nchr1:clu1\tSuccess\t0.01\t0.02\n"
        )
        prefix.with_name("leaf_effect_sizes.txt").write_text(
            "intron\tdeltapsi_group1\nchr1:1:3:clu1\t-0.2\nchr1:1:5:clu1\t0.2\n"
        )
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", execute)
    got = run_splicing(
        "leafcutter",
        "junction_counts",
        p,
        hashes(p),
        image_id=PIN,
        output_dir=tmp_path,
        mounted=True,
    )
    assert got["status"] == "completed" and got["metrics"]["tested_clusters"] == 1
    assert got["input_sha256s"]["junction_counts"] == hashes(p)["junction_counts"]
    import io

    encoded = io.BytesIO()
    with gzip.GzipFile(filename="", fileobj=encoded, mode="wb", mtime=0) as archive:
        archive.write(original)
    assert (
        got["junction_projection_sha256"]
        == hashlib.sha256(encoded.getvalue()).hexdigest()
    )

    for name, sha in got["output_sha256s"].items():
        assert (
            hashlib.sha256(
                (tmp_path / got["output_directory"] / name).read_bytes()
            ).hexdigest()
            == sha
        )


def _native_npz(path, scale=1, *, info=None, coverage=None):
    info = (
        info
        if info is not None
        else np.array(
            [(b"g:s:1", 1, 3, 4, 2), (b"g:s:1", 1, 5, 3, 1)],
            dtype=[
                ("f0", "S8"),
                ("f1", "i4"),
                ("f2", "i4"),
                ("f3", "f4"),
                ("f4", "f4"),
            ],
        )
    )
    with path.open("wb") as f:
        np.savez(
            f,
            junc_info=info,
            coverage=np.full((2, 4), float(scale)) if coverage is None else coverage,
            meta=np.array(["u"]),
            lsv_types=np.array([(b"g:s:1", b"s")], dtype=[("f0", "S8"), ("f1", "S1")]),
        )


def test_majiq_demands_native_junction_fields_and_matching_finite_coverage(tmp_path):
    build = tmp_path / "test.majiq"
    with build.open("wb") as f:
        np.savez(f, gene=np.array([5, 9]))
    with pytest.raises(ValueError, match="missing_splicing_measurements"):
        _validate_majiq_build(build)
    _native_npz(build)
    assert _validate_majiq_build(build) == {("g:s:1", 1, 3), ("g:s:1", 1, 5)}
    with build.open("rb") as stream:
        assert _validate_majiq_build(stream) == {("g:s:1", 1, 3), ("g:s:1", 1, 5)}
    for invalid in [
        np.ones((1, 4)),
        np.full((2, 4), float("nan")),
        np.full((2, 4), -0.1),
    ]:
        _native_npz(build, coverage=invalid)
        with pytest.raises(ValueError, match="missing_splicing_measurements"):
            _validate_majiq_build(build)
    fake = np.zeros(
        2,
        dtype=[
            ("gene", "S8"),
            ("start", "i4"),
            ("end", "i4"),
            ("x", "f4"),
            ("y", "f4"),
        ],
    )
    _native_npz(build, info=fake)
    with pytest.raises(ValueError, match="missing_splicing_measurements"):
        _validate_majiq_build(build)


def _majiq_files(tmp_path):
    p = inputs(tmp_path)
    del p["junction_counts"]
    graph = tmp_path / "splicegraph.sql"
    with sqlite3.connect(graph) as db:
        db.execute("create table gene (id text)")
    p["splicegraph"] = graph
    for i in range(10):
        path = tmp_path / f"s{i}.majiq"
        _native_npz(path, i + 1)
        p[f"build_s{i}"] = path
    return p


def test_majiq_version_mismatch_has_no_success_receipt(tmp_path, monkeypatch):
    p = _majiq_files(tmp_path)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, b"majiq 3.1.0", b""),
    )
    result = run_splicing(
        "majiq_v2",
        "majiq_build",
        p,
        hashes(p),
        image_id=PIN,
        output_dir=tmp_path,
        mounted=True,
    )
    assert result["status"] == "unavailable" and "output_sha256s" not in result


@pytest.mark.parametrize(
    "outcome",
    [
        "matching",
        "wrong_group",
        "wrong_event",
        "inverted_delta",
        "header_only",
        "voila_only",
        "invalid_numeric",
        "missing_delta",
        "voila_failed",
    ],
)
def test_majiq_output_requires_per_arm_junctions_and_quantified_contrast(
    tmp_path, monkeypatch, outcome
):
    from pathlib import Path

    p = _majiq_files(tmp_path)

    def execute(cmd, **kwargs):
        if cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, b"MAJIQ v2.5", b"")
        if cmd[0] == "majiq":
            assert cmd[3] == "1" and cmd[cmd.index("-n") + 1 : cmd.index("-grp1")] == [
                "group0",
                "group1",
            ]
            out = Path(cmd[cmd.index("-o") + 1])
            if outcome != "missing_delta":
                import h5py

                with h5py.File(out / "group0-group1.deltapsi.voila", "w") as h5:
                    h5.create_dataset("fixture", data=[1])
        else:
            assert cmd[:2] == ["voila", "tsv"] and "--show-all" in cmd
            assert Path(cmd[2]).read_bytes() == p["splicegraph"].read_bytes()
            assert Path(cmd[3]).is_file() and cmd[-2] == "-f"
            if outcome == "voila_failed":
                return subprocess.CompletedProcess(cmd, 2, b"", b"export failed")
            if outcome == "voila_only":
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            header = (
                "# MAJIQ output\nLSV ID\tJunctions coords\t"
                "group0 E(PSI) per LSV junction\t"
                "group1 Mean PSI\tMean dPSI per LSV junction"
            )
            row = "g:s:1\t1-3;1-5\t0.7;0.3\t0.5;0.5\t-0.2;0.2"
            if outcome == "wrong_group":
                header = header.replace("group1", "unrelated")
            mutations = {
                "wrong_event": ("1-5", "1-8"),
                "inverted_delta": ("-0.2;0.2", "0.2;-0.2"),
                "invalid_numeric": ("-0.2;0.2", "NaN;0.2"),
            }
            if outcome in mutations:
                row = row.replace(*mutations[outcome])
            Path(cmd[-1]).write_text(
                header + "\n" + (row + "\n" if outcome != "header_only" else "")
            )
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", execute)
    result = run_splicing(
        "majiq_v2",
        "majiq_build",
        p,
        hashes(p),
        image_id=PIN,
        output_dir=tmp_path,
        mounted=True,
    )
    if outcome == "matching":
        assert (
            result["status"] == "completed" and result["metrics"]["reported_lsvs"] == 1
        )
        quant, export = result["command_records"]
        assert quant["exit_code"] == export["exit_code"] == 0
        assert (
            quant["output_sha256s"]["group0-group1.deltapsi.voila"]
            == export["input_sha256s"]["group0-group1.deltapsi.voila"]
        )
        assert export["input_sha256s"]["splicegraph"] == hashes(p)["splicegraph"]
        assert (
            export["output_sha256s"]["verified.deltapsi.tsv"]
            == result["output_sha256s"]["verified.deltapsi.tsv"]
        )
    else:
        assert result["status"] == "unverified" and "output_sha256s" not in result


def test_majiq_splicegraph_missing_or_not_database_refuses_before_execution(tmp_path):
    p = _majiq_files(tmp_path)
    graph = p.pop("splicegraph")
    for case in ("missing", "invalid"):
        if case == "invalid":
            graph.write_bytes(b"not a sqlite splice graph")
            p["splicegraph"] = graph
        with pytest.raises(ValueError, match="verified_majiq_splicegraph_required"):
            run_splicing(
                "majiq_v2",
                "majiq_build",
                p,
                hashes(p),
                image_id=PIN,
                output_dir=tmp_path,
                mounted=True,
            )
