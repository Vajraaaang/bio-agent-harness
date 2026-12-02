"""Static checks of a script's frozen source, output declarations, and data use."""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
from pathlib import Path

from devbench.engine.dispatch_deadline import remaining
from devbench.engine.workflow_operations import OperationBlocked

from .schemas import ARTIFACT, REPRESENTATIONS

_HOST_RESOURCE = re.compile(
    r"/(?:proc/1(?:/|\b)|(?:var/)?run/docker\.sock\b|sys/fs/cgroup(?:/|\b))"
)
_COUNT_MODEL = re.compile(r"\b(?:DESeqDataSet\w*|DESeq|pydeseq2|DGEList|glmGamPoi)\b")
_OUTPUT_FIELDS = {
    "path",
    "filename",
    "name",
    "port",
    "kind",
    "format",
    "representation_class",
    "sidecar_port",
}


def _reserved_report_output(port, path):
    p = str(port).casefold()
    leaf = Path(path).name.casefold()
    suffixes = (
        "_render_report",
        ".render_report",
        "_figure_report",
        ".figure_report",
    )
    leaf_suffixes = tuple(suffix + ".json" for suffix in suffixes)
    return (
        p in {"render_report", "figure_report"}
        or p.endswith(suffixes)
        or leaf in {"render_report.json", "figure_report.json"}
        or leaf.endswith(leaf_suffixes)
    )


def _outputs(specs):
    from .execution import _declarations

    for item in specs:
        if isinstance(item, str):
            continue
        if not isinstance(item, dict) or set(item) - _OUTPUT_FIELDS:
            raise OperationBlocked("invalid_request")
        if len({"path", "filename", "name"} & item.keys()) != 1:
            raise OperationBlocked("invalid_request")
    outputs = _declarations(specs, Path("/outputs"))
    if len({item["path"] for item in outputs.values()}) != len(outputs):
        raise OperationBlocked("invalid_request")
    fields = ARTIFACT["properties"]
    for port, item in outputs.items():
        if (
            _reserved_report_output(port, item["path"])
            or item["kind"] not in fields["kind"]["enum"]
            or item["format"] not in fields["format"]["enum"]
            or item["representation_class"] not in REPRESENTATIONS["enum"]
        ):
            raise OperationBlocked("invalid_request")
        if item["kind"] == "figure":
            sidecar = item.get("sidecar_port", port + "_sidecar")
            if (
                not isinstance(sidecar, str)
                or outputs.get(sidecar, {}).get("kind") != "plot_sidecar"
            ):
                raise OperationBlocked("invalid_request")


def check_source(code):
    """Parse without executing user code and withhold parser text on error."""
    source = code["source_code"]
    _outputs(code["expected_outputs"])
    if _HOST_RESOURCE.search(source):
        raise OperationBlocked("input_scope_violation")
    if code["language"] == "python":
        try:
            ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            raise OperationBlocked("invalid_request") from None
        return []
    rscript = shutil.which("Rscript")
    if rscript is None:
        return ["R syntax must be checked by the pinned interpreter before execution."]
    try:
        parsed = subprocess.run(
            [rscript, "--vanilla", "-e", 'invisible(parse(file("stdin")))'],
            input=source.encode(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=Path("/"),
            env={"PATH": os.defpath, "LC_ALL": "C.UTF-8"},
            timeout=remaining(1.2),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ["R syntax must be checked by the pinned interpreter before execution."]
    if parsed.returncode:
        raise OperationBlocked("invalid_request")
    return []


def input_warnings(code, records, *, plan=None):
    source = code["source_code"]
    warnings = []
    if _COUNT_MODEL.search(source) and not all(
        ref["detail"].get("count_1_verified")
        for ref in records
        if ref["ref"]["kind"] == "expression_matrix"
    ):
        warnings.append(
            "Count-model syntax uses an input without verified raw count ancestry."
        )
    if re.search(r"\btrain(?:ing)?\b", source, re.I) and re.search(
        r"\b(?:holdout|evaluation|test_ids)\b", source, re.I
    ):
        warnings.append(
            "The script refers to both training and evaluation identifiers."
        )
    sizes = [
        ref["ref"].get("size_bytes", 0)
        for ref in records
        if isinstance(ref.get("ref"), dict)
        and isinstance(ref["ref"].get("size_bytes"), int)
    ]
    max_mb = max(sizes, default=0) / (1024 * 1024)
    override_mb = ((plan or {}).get("resource_override") or {}).get("memory_mb")
    if (
        isinstance(override_mb, int)
        and max_mb >= 512
        and override_mb < int(max_mb * 1.5)
    ):
        warnings.append(
            f"Explicit resource_override.memory_mb ({override_mb} MiB) is small "
            f"relative to the largest bound input ({int(max_mb)} MiB) and may "
            "trigger OOMKilled."
        )
    elif max_mb >= 1024 and re.search(r"\bread_h5ad\s*\(", source):
        warnings.append(
            "Large H5AD inputs (>1 GiB) with read_h5ad may eagerly load layers/obsm "
            "even in backed mode; container memory auto-scales within engine limits, "
            "or stream target datasets directly via h5py to minimize peak RAM."
        )
    return warnings
