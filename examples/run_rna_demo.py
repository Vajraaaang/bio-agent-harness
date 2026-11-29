"""Run the synthetic RNA-seq walkthroughs over local STDIO MCP."""

import argparse
import asyncio
import base64
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from devbench.daemon.ipc import stop_daemon

EXAMPLES = Path(__file__).resolve().parent


def input_file(path: Path, file_kind: str = "expression") -> dict:
    return {
        "path": str(path),
        "file_kind": file_kind,
        "data_classification": "synthetic",
    }


async def bulk(call, input_root: Path) -> dict:
    counts = input_file(input_root / "counts.csv")
    design = input_file(input_root / "design.csv", "metadata")
    await call("inspect_inputs", {"inputs": [counts, design]})
    counts_reg = await call(
        "register_investigation_input",
        {
            "input": {**counts, "investigation_role": "primary_cohort"},
            "representation_class": "count_1_raw_counts",
            "provenance_declaration": {
                "origin": "user_declaration",
                "source": "synthetic bulk example",
                "count_provenance": (
                    "Integer synthetic counts generated for this example."
                ),
            },
        },
    )
    design_reg = await call(
        "register_investigation_input",
        {
            "session_id": counts_reg["session_id"],
            "expected_revision": counts_reg["revision"],
            "input": {**design, "investigation_role": "primary_cohort"},
            "representation_class": "metadata_only",
            "provenance_declaration": {
                "origin": "user_declaration",
                "source": "synthetic bulk example",
            },
        },
    )
    session_id = counts_reg["session_id"]
    counts_art = counts_reg["artifact"]
    design_art = design_reg["artifact"]
    answer = await call(
        "check_answerability",
        {
            "session_id": session_id,
            "question_text": "Differential expression between treated and control.",
            "axis_b_class": "B1",
            "assay": "bulk_rna_seq",
            "entry_point": "count_matrix",
            "artifact_ids": [counts_art["artifact_id"], design_art["artifact_id"]],
            "design": {
                "metadata_artifact_id": design_art["artifact_id"],
                "formula": "~ condition + batch",
                "contrast": {
                    "factor": "condition",
                    "numerator": "treated",
                    "denominator": "control",
                },
                "biological_unit": "donor_id",
                "batch_columns": ["batch"],
            },
        },
    )
    if (
        answer["status"] != "refused"
        or answer["epistemic_state"] != "E_ABSTAIN"
        or set((answer.get("design_diagnostics") or {}).get("confounded_terms", []))
        != {"condition", "batch"}
    ):
        raise RuntimeError(f"Unexpected bulk design outcome ({answer['reason']})")
    plan = await call(
        "freeze_analysis_plan",
        {
            "session_id": session_id,
            "branch_id": "primary",
            "epistemic_purpose": "qc_diagnostic",
            "objective": "Describe the stored synthetic bulk counts.",
            "plan_kind": "tier1_kernel",
            "kernel": {"kernel_id": "matrix_audit", "version": "1", "parameters": {}},
            "input_bindings": {
                "expression": {
                    key: counts_art[key] for key in ("artifact_id", "sha256")
                }
            },
        },
    )
    identity = {key: plan[key] for key in ("session_id", "plan_id", "plan_sha256")}
    run = await call("submit_reviewed_run", identity)
    run_key = {key: run[key] for key in ("session_id", "run_id")}
    while run["status"] in {"queued", "running"}:
        await asyncio.sleep(0.5)
        run = await call("get_run_status", run_key)
    if run["status"] != "completed":
        raise RuntimeError(
            f"Matrix audit ended with status {run['status']}. See trace.json."
        )
    receipt = await call("get_run_receipt", run_key)
    return {
        "bulk_de": {
            "status": answer["status"],
            "reason": answer["reason"],
            "epistemic_state": answer["epistemic_state"],
            "design_diagnostics": answer["design_diagnostics"],
        },
        "matrix_audit": {
            "status": run["status"],
            "claim_tier": receipt["claim_tier"],
            "metrics": receipt["metrics"],
            "replay_bundle_sha256": receipt["replay_bundle_sha256"],
        },
    }


def write_single_cell_fixture(input_root: Path) -> dict:
    import numpy as np
    import pandas as pd
    from anndata import AnnData

    observations = []
    for condition in ("control", "treated"):
        for donor_index in range(1, 4):
            donor = f"{condition}_{donor_index}"
            for cell_index in range(12):
                extra_capture = donor_index == 1 and cell_index >= 6
                label = (
                    "Target"
                    if cell_index < (3 if condition == "control" else 5)
                    else "Reference"
                )
                observations.append(
                    {
                        "donor_id": donor,
                        "capture_id": f"{donor}_{'b' if extra_capture else 'a'}",
                        "condition": condition,
                        "cell_type": label,
                        "batch": "batch_b"
                        if extra_capture or donor_index == 2
                        else "batch_a",
                    }
                )
    obs = pd.DataFrame(observations)
    obs.index = [f"cell_{index}" for index in range(len(obs))]
    counts = np.random.default_rng(13).poisson(4, (len(obs), 6)).astype("int32")
    cells = AnnData(counts, obs=obs)
    cells.layers["counts"] = counts.copy()
    input_root.mkdir(mode=0o700)
    cells.write_h5ad(input_root / "cells.h5ad")
    return {
        "cells": cells.n_obs,
        "captures": int(obs["capture_id"].nunique()),
        "donors_by_condition": obs.groupby("condition")["donor_id"].nunique().to_dict(),
        "target_cells_by_condition": obs[obs["cell_type"] == "Target"]
        .groupby("condition")
        .size()
        .to_dict(),
    }


async def single_cell(call, input_root: Path) -> dict:
    cells = input_file(input_root / "cells.h5ad")
    await call("inspect_inputs", {"inputs": [cells]})
    cells_reg = await call(
        "register_investigation_input",
        {
            "input": {**cells, "investigation_role": "primary_cohort"},
            "representation_class": "count_1_raw_counts",
            "provenance_declaration": {
                "origin": "user_declaration",
                "source": "synthetic single-cell example",
                "count_provenance": "Integer counts generated by this example.",
            },
        },
    )
    session_id = cells_reg["session_id"]
    cells_art = cells_reg["artifact"]
    results = {}
    for name, axis_b_class, question in (
        (
            "pseudobulk",
            "B1",
            "Differential cell state between treated and control across donors.",
        ),
        (
            "composition",
            "B3",
            "Compositional abundance differences between treated and control.",
        ),
    ):
        answer = await call(
            "check_answerability",
            {
                "session_id": session_id,
                "question_text": question,
                "axis_b_class": axis_b_class,
                "assay": "single_cell_rna_seq",
                "entry_point": "annotated_object",
                "artifact_ids": [cells_art["artifact_id"]],
            },
        )
        results[name] = {
            "status": answer["status"],
            "reason": answer["reason"],
            "epistemic_state": answer["epistemic_state"],
        }
    return results


async def demo(scenario: str, output: Path) -> dict:
    input_root = (
        EXAMPLES / "bulk-rnaseq" / "data" if scenario == "bulk" else output / "inputs"
    )
    fixture = (
        write_single_cell_fixture(input_root) if scenario == "single-cell" else None
    )
    workspace = output / "workspace"
    options = StdioServerParameters(
        command=sys.executable,
        args=[
            "-I",
            "-B",
            "-m",
            "devbench.platform.cli",
            "mcp",
            "--input-root",
            str(input_root),
            "--workspace",
            str(workspace),
            "--no-auto-browser",
        ],
        env={
            key: os.environ[key]
            for key in ("PATH", "PYTHONPATH", "DYLD_LIBRARY_PATH", "LD_LIBRARY_PATH")
            if key in os.environ
        },
    )
    trace = []
    try:
        async with asyncio.timeout(90), stdio_client(options) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()

                async def call(name, arguments):
                    reply = await client.call_tool(name, arguments)
                    response = dict(reply.structuredContent or {})
                    preview = response.pop("figure_preview", None)
                    if preview and preview.startswith("data:image/png;base64,"):
                        image = base64.b64decode(
                            preview.split(",", 1)[1], validate=True
                        )
                        (output / "figure.png").write_bytes(image)
                        response["figure_preview"] = "figure.png"
                    trace.append(
                        {
                            "tool": name,
                            "arguments": arguments,
                            "response": response,
                            "is_error": reply.isError,
                        }
                    )
                    if reply.isError or not response:
                        reason = response.get("reason", "missing response")
                        raise RuntimeError(f"{name} failed ({reason}).")
                    return response

                if scenario == "bulk":
                    return await bulk(call, input_root)
                return {"fixture": fixture, **(await single_cell(call, input_root))}
    finally:
        (output / "trace.json").write_text(
            json.dumps(trace, indent=2) + "\n", encoding="utf-8"
        )
        if workspace.exists():
            try:
                stop_daemon(workspace)
            except ValueError:
                pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=("bulk", "single-cell"))
    parser.add_argument(
        "--output", required=True, type=Path, help="New absolute output directory"
    )
    args = parser.parse_args()
    if not args.output.is_absolute() or args.output.exists():
        parser.error("--output must be a new absolute directory")
    args.output.mkdir(mode=0o700, parents=True)
    summary = asyncio.run(demo(args.scenario, args.output.resolve()))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
