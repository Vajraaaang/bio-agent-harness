"""Custody-verified Companion Studio report assembly, Plotly synthesis, and package export."""

from __future__ import annotations

import csv
import gzip
import hashlib
import html
import io
import json
import math
import os
import re
import stat
import zipfile
from collections.abc import Callable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pandas as pd
import pyarrow.parquet as pq

from devharness.bio.viz.plot_spec import EpistemicPlotHeader
from devharness.bio.viz.plotly_builder import (
    TRIMMED_PLOTLY_CONFIG,
    synthesize_plotly_from_table,
    validate_plotly_figure,
)
from devharness.custody.canonical import canonical_json_bytes, parse_strict_json, sha256_bytes
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import evaluate_stopping
from devharness.custody.fs import FILE_FLAGS
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import WorkspacePolicy, load_workspace_policy
from devharness.custody.v2_scope import RETIRED as RETIRED_AUTHORITY
from devharness.custody.v2_scope import RETIREMENT_POLICY as POLICY
from devharness.interfaces.retirement import (
    INVALID_FAMILY,
    NO_ESTIMATE,
    WITHDRAWN,
    UnverifiedFamily,
    compute_withdrawals,
    current_artifact_rows,
    estimate_mask,
    mark_withdrawn,
    mark_withdrawn_seals,
    require_current,
    retired_session,
)
from devharness.interfaces.workspace_ops import (
    WorkspaceKernelService,
    is_de_result_columns,
    read_tabular_file,
    sanitize_finite_records,
    sanitize_finite_value,
)

_TABULAR_FORMATS = frozenset({"csv", "tsv", "parquet", "pq", "arrow", "ipc"})
_FIGURE_FORMATS = frozenset({"png", "svg", "pdf", "plotly_json"})
_CODE_FORMATS = frozenset({"py", "r", "sh"})
_TIER_RANK = {"none": 0, "L1": 1, "L2": 2, "L3": 3}
_TIER_LABELS = {
    "L3": "L3 · Corroborated",
    "L2": "L2 · Calibrated",
    "L1": "L1 · Execution verified",
    "none": "Pending",
}
_TIER_READABLE_LABELS = {
    "L3": "Corroborated (L3 of 4)",
    "L2": "Calibrated (L2 of 4)",
    "L1": "Exploratory (L1 of 4)",
    "none": "Pending (0 of 4)",
}
_FIXED_ZIP_TIME = (2025, 1, 1, 0, 0, 0)
_MAX_PROVENANCE_SIDECAR_BYTES = 1024 * 1024
_MAX_PREVIEW_TABLE_BYTES = 256 * 1024
_MAX_SCHEMA_SCAN_BYTES = 16 * 1024 * 1024
_MAX_PREVIEW_TABLES = 6
_MAX_PREVIEW_ROWS = 20
_MAX_PREVIEW_COLS = 12
_MAX_SIDECAR_PREVIEW_ROWS = 40
_MAX_INLINE_CODE_PREVIEW_CHARS = 40_000
_MAX_SUMMARY_JSON_BYTES = 256 * 1024
_NATURAL_TOKEN_RE = re.compile(r"(\d+)")
_STAGE_COLUMN_NAMES = frozenset({"stage", "age", "timepoint", "day", "developmental_stage"})
_STAGE_TREND_SEP_RE = re.compile(r",\s*(?=[EePpDd]\d+\b)")
_VENDOR_DIR = Path(__file__).resolve().parent / "studio_vendor"
_PLOTLY_GZ_PATH = _VENDOR_DIR / "plotly-strict.min.js.gz"
_PLOTLY_EXPECTED_JS_SHA256 = "df71db19347acf7e283ced77d1c54d06f1f9583219952319d8a6fd749e3b3927"
_DOCSTRING_LINE_RE = re.compile(r'^\s*(?:"""|\'\'\')([^"\'\n]{4,180})')


def _parse_json_obj(raw: Any) -> dict[str, Any]:
    if not raw or not isinstance(raw, str):
        return {}
    try:
        parsed = parse_strict_json(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def natural_sort_key(text: str) -> tuple[tuple[int, int | str], ...]:
    """Return a natural alphanumeric sort key (e.g. e09 < e10 < e11, E9 < E10 < E11)."""
    parts = _NATURAL_TOKEN_RE.split(text.strip().casefold())
    key: list[tuple[int, int | str]] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part))
    return tuple(key)


def _humanize_name(raw_name: str) -> str:
    stem = Path(raw_name).stem
    stem = re.sub(r"_(?:plot|table|data)$", "", stem, flags=re.IGNORECASE)
    suffix = ""
    if stem.lower().endswith("_percent"):
        stem = stem[:-8]
        suffix = " (%)"
    elif stem.lower().endswith("_pp"):
        stem = stem[:-3]
        suffix = " (pp)"
    words = [w for w in re.split(r"[_\-\s]+", stem) if w]
    if not words:
        return raw_name
    formatted: list[str] = []
    for idx, word in enumerate(words):
        if re.fullmatch(r"[EePp]\d+", word):
            formatted.append(word.upper())
        elif word.lower() in {"de", "qc", "pca", "umap", "lodo", "rna", "scrna", "snrna"}:
            formatted.append(word.upper())
        elif idx == 0:
            formatted.append(word.capitalize())
        else:
            formatted.append(word.lower())
    return " ".join(formatted) + suffix


def _extract_code_title(inline_code: str | None, fallback: str) -> str:
    if inline_code:
        m = _DOCSTRING_LINE_RE.match(inline_code)
        if m:
            title = m.group(1).strip().rstrip(".")
            if title:
                return title
    return _humanize_name(fallback)


def _stat_workspace_file(
    ops: WorkspaceKernelService,
    rel_path: str,
) -> tuple[Path | None, int | None]:
    try:
        resolved = ops.resolve_ws_path(rel_path, allow_managed_state=True)
    except (PermissionError, ValueError, OSError):
        return None, None
    try:
        fd = os.open(resolved, FILE_FLAGS | os.O_RDONLY)
    except OSError:
        return None, None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, None
        return resolved, int(info.st_size)
    finally:
        os.close(fd)


def _read_bounded_json_file(
    path: Path, limit: int = _MAX_PROVENANCE_SIDECAR_BYTES
) -> dict[str, Any]:
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        fd = os.open(path, FILE_FLAGS | os.O_RDONLY)
    except OSError:
        return {}
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return {}
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(limit + 1)
    except OSError:
        return {}
    if len(raw) > limit:
        return {}
    try:
        parsed = parse_strict_json(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def read_provenance_sidecar(fig_path: Path) -> dict[str, Any]:
    return _read_bounded_json_file(Path(f"{fig_path}.provenance.json"))


def _read_companion_plotly_json(fig_path: Path) -> dict[str, Any]:
    candidates = (
        fig_path.with_suffix(".plotly.json"),
        Path(f"{fig_path}.plotly.json"),
    )
    for cand in candidates:
        doc = _read_bounded_json_file(cand, limit=4 * 1024 * 1024)
        if doc and isinstance(doc.get("data"), list):
            return doc
    return {}


@lru_cache(maxsize=1)
def load_vendored_plotly_bytes() -> tuple[bytes, bytes]:
    """Return verified (gzip_bytes, plain_js_bytes) for the offline vendored Plotly bundle."""
    if not _PLOTLY_GZ_PATH.is_file():
        raise FileNotFoundError(f"Vendored offline Plotly asset missing: {_PLOTLY_GZ_PATH}")
    gz_bytes = _PLOTLY_GZ_PATH.read_bytes()
    plain_bytes = gzip.decompress(gz_bytes)
    if hashlib.sha256(plain_bytes).hexdigest() != _PLOTLY_EXPECTED_JS_SHA256:
        raise RuntimeError("Vendored offline Plotly bundle SHA-256 verification failed")
    return gz_bytes, plain_bytes


def _representation_label(
    *,
    measurement_class: str,
    count_1_verified: bool,
    fmt: str,
    meta: dict[str, Any],
    name: str,
) -> str:
    if count_1_verified and measurement_class == "raw_integer_counts":
        return "Raw integer counts (COUNT-1)"
    if count_1_verified and measurement_class == "length_scaled_expected_counts":
        return "Length-scaled expected counts (COUNT-1)"
    if measurement_class == "ambient_adjusted_counts":
        return "Ambient-adjusted counts"
    if measurement_class == "continuous_normalized":
        sel_layer = str(meta.get("selected_layer") or "").strip().lower()
        if sel_layer in {
            "counts",
            "layers/counts",
            "raw_counts",
            "layers/raw_counts",
            "raw",
            "raw.x",
        }:
            return "Stored counts layer (COUNT-1 unverified)"
        low_name = name.lower()
        reasons = meta.get("reasons")
        reason_str = " ".join(str(x).lower() for x in reasons) if isinstance(reasons, list) else ""
        if fmt.lower() == "h5ad" and ("latent" in reason_str or "integrated" in low_name):
            return "Integrated latent or graph"
        return "Continuous / normalized"
    if measurement_class == "metadata_only":
        return "Metadata table"
    if measurement_class == "plot_spec":
        return "Exported figure"
    return "Derived result"


def _classify_artifact_role(source_lane: str, meas_class: str, fmt_low: str) -> str:
    if source_lane == "intake":
        return "input"
    if meas_class == "plot_spec" or fmt_low in _FIGURE_FORMATS:
        return "figure"
    if fmt_low in _TABULAR_FORMATS:
        return "table"
    if fmt_low in _CODE_FORMATS:
        return "code"
    return "metadata"


def _classify_table_role(name: str, is_de: bool) -> tuple[str, int]:
    low = name.lower()
    if any(k in low for k in ("research_findings", "key_findings", "findings")):
        return "findings", 10
    if any(k in low for k in ("program_detection", "stage_summary", "program_summary")):
        return "summary", 20
    if any(k in low for k in ("dataset_summary", "cohort_summary", "study_summary")):
        return "summary", 25
    if any(k in low for k in ("tbl_cmp_", "branch_compare")):
        return "sensitivity", 28
    if any(k in low for k in ("composition_decomposition", "contrast_sensitivity", "sensitivity")):
        return "sensitivity", 30
    if any(k in low for k in ("within_label_detection", "marker_detection", "within_label_sum")):
        return "summary", 35
    if "verification" in low:
        return "verification", 40
    if is_de:
        return "de", 45
    if "summary" in low and "capture" not in low:
        return "summary", 60
    if any(k in low for k in ("capture_", "inventory", "eligible_stratum", "_plot")):
        return "detail", 80
    return "detail", 70


def _sanitize_table_cell(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int)):
        return val
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, bytes):
        try:
            return val.decode("utf-8")
        except UnicodeDecodeError:
            return "<binary>"
    cleaned = sanitize_finite_value(val)
    if isinstance(cleaned, (str, int, float, bool)) or cleaned is None:
        return cleaned
    return str(cleaned)


def _inspect_tabular_schema(
    resolved_path: Path | None,
    fmt_low: str,
    size_bytes: int | None,
) -> tuple[int | None, list[str] | None]:
    if resolved_path is None or not resolved_path.is_file():
        return None, None
    try:
        if fmt_low in {"parquet", "pq"}:
            meta = pq.read_metadata(resolved_path)
            schema = pq.read_schema(resolved_path)
            return int(meta.num_rows), [str(n) for n in schema.names]
        if fmt_low in {"csv", "tsv"}:
            delim = "\t" if fmt_low == "tsv" else ","
            with resolved_path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                reader = csv.reader(fh, delimiter=delim)
                header = next(reader, None)
                cols = [str(c) for c in header] if header else None
                if size_bytes is not None and size_bytes <= _MAX_SCHEMA_SCAN_BYTES:
                    n_rows = sum(1 for _ in reader)
                else:
                    n_rows = None
            return n_rows, cols
        if fmt_low in {"arrow", "ipc"} and (
            size_bytes is None or size_bytes <= _MAX_SCHEMA_SCAN_BYTES
        ):
            df = read_tabular_file(resolved_path)
            return int(len(df)), [str(c) for c in df.columns]
    except Exception:
        return None, None
    return None, None


def sort_dataframe_naturally(df: pd.DataFrame) -> pd.DataFrame:
    """Sort stage/contrast rows in natural chronological order (e.g. E9 -> E10 -> E11)."""
    if df.empty or len(df) > 2000:
        return df
    cols_lower = {str(c).casefold(): str(c) for c in df.columns}
    if "earlier" in cols_lower and "later" in cols_lower:
        c_early, c_late = cols_lower["earlier"], cols_lower["later"]
        keys = [
            (natural_sort_key(str(e)), natural_sort_key(str(la)), idx)
            for idx, (e, la) in enumerate(zip(df[c_early], df[c_late], strict=False))
        ]
        order = [idx for _, _, idx in sorted(keys)]
        return df.iloc[order].reset_index(drop=True)
    stage_col = next((cols_lower[c] for c in _STAGE_COLUMN_NAMES if c in cols_lower), None)
    if stage_col is None:
        return df
    sec_col = next(
        (
            cols_lower[c]
            for c in ("celltypes", "label", "batch", "capture", "program")
            if c in cols_lower
        ),
        None,
    )
    if sec_col is not None:
        keys2 = [
            (natural_sort_key(str(s)), natural_sort_key(str(b)), idx)
            for idx, (s, b) in enumerate(zip(df[stage_col], df[sec_col], strict=False))
        ]
        order2 = [idx for _, _, idx in sorted(keys2)]
        return df.iloc[order2].reset_index(drop=True)
    keys1 = [(natural_sort_key(str(s)), idx) for idx, s in enumerate(df[stage_col])]
    order1 = [idx for _, idx in sorted(keys1)]
    return df.iloc[order1].reset_index(drop=True)


def _extract_literature_citations(conn: Any, session_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT payload_json FROM events "
        "WHERE kind = 'literature_search' AND session_id IN (?, '_workspace') "
        "ORDER BY seq DESC",
        (session_id,),
    ).fetchall()
    seen: set[tuple[str, str]] = set()
    citations: list[dict[str, Any]] = []
    for row in rows:
        payload = _parse_json_obj(row["payload_json"])
        provider = str(payload.get("provider") or "")
        raw_items = payload.get("results") or payload.get("items") or payload.get("citations") or []
        if not isinstance(raw_items, list):
            continue
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            doi = str(item.get("doi") or "").strip()
            pmid = str(item.get("pmid") or "").strip()
            ident = doi or pmid or str(item.get("identifier") or item.get("id") or "").strip()
            dedup_key = (title.casefold(), ident.casefold())
            if not (title or ident) or dedup_key in seen:
                continue
            seen.add(dedup_key)
            url = str(item.get("url") or "").strip()
            if not url and doi:
                url = doi if doi.startswith("https://") else f"https://doi.org/{doi}"
            elif not url and pmid:
                url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
            citations.append(
                {
                    "title": title or ident,
                    "authors": str(item.get("authors") or item.get("authorString") or ""),
                    "year": str(item.get("year") or item.get("pubYear") or ""),
                    "journal": str(item.get("journal") or item.get("journalTitle") or ""),
                    "identifier": ident,
                    "url": url,
                    "provider": provider or str(item.get("provider") or ""),
                }
            )
    return citations


def _process_aim_rows(
    aim_rows: list[Any], *, session_title: str
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[str],
    str | None,
    str,
    dict[str, Any],
]:
    aims: list[dict[str, Any]] = []
    estimands: list[str] = []
    provenance_notes: list[str] = []
    abstained_aims: list[dict[str, Any]] = []
    unmet_gates: list[str] = []
    design_details: dict[str, Any] = {}

    for r in aim_rows:
        defn = _parse_json_obj(r["definition_json"])
        outcome_obj = _parse_json_obj(r["outcome_json"])
        raw_gates = outcome_obj.get("blocking_gates")
        gates = [str(g) for g in raw_gates] if isinstance(raw_gates, list) else []
        est = str(r["estimand"] or "").strip()
        if est and est not in estimands:
            estimands.append(est)
        src_note = defn.get("cohort_and_parameters_source")
        if (
            isinstance(src_note, str)
            and src_note.strip()
            and src_note.strip() not in provenance_notes
        ):
            provenance_notes.append(src_note.strip())
        for detail_key in (
            "cohort",
            "marker_panels",
            "gene_universe",
            "measurement",
            "biological_unit",
            "sensitivity",
            "stage_labels",
            "design_rank",
            "design_columns",
            "raw_count_lineage_verified",
        ):
            if detail_key in defn and detail_key not in design_details:
                design_details[detail_key] = defn[detail_key]

        item = {
            "aim_id": str(r["aim_id"]),
            "branch_id": str(r["branch_id"]) if "branch_id" in r.keys() else "",
            "kind": str(r["kind"]),
            "question": str(r["question"]),
            "estimand": est,
            "claim_type": str(r["claim_type"]),
            "epistemic_state": str(r["epistemic_state"]),
            "claim_tier": str(r["claim_tier"]),
            "disposition": str(r["disposition"]),
            "blocking_gates": gates,
        }
        aims.append(item)
        if item["epistemic_state"] == "E_ABSTAIN":
            abstained_aims.append(
                {
                    "aim_id": item["aim_id"],
                    "question": item["question"],
                    "blocking_gates": gates,
                }
            )
        for gate in gates:
            if gate not in unmet_gates:
                unmet_gates.append(gate)

    headline = session_title
    sealed_aims = [a for a in aims if a["epistemic_state"] == "E6"]
    active_aims = [a for a in aims if a["epistemic_state"] != "E_ABSTAIN"]
    if sealed_aims:
        headline = sealed_aims[0]["question"]
    elif active_aims:
        headline = active_aims[0]["question"]
    elif aims:
        headline = aims[0]["question"]

    design_parts: list[str] = []
    if estimands:
        design_parts.append(" ".join(e if e.endswith(".") else f"{e}." for e in estimands))
    if provenance_notes:
        design_parts.append(" ".join(provenance_notes))
    design_summary = " ".join(design_parts) if design_parts else None
    return aims, abstained_aims, unmet_gates, design_summary, headline, design_details


def _table_preview_from_df(
    *,
    df: pd.DataFrame,
    aid: str,
    name: str,
    session_id: str,
    role: str,
    max_rows: int = _MAX_PREVIEW_ROWS,
    max_cols: int = _MAX_PREVIEW_COLS,
) -> dict[str, Any] | None:
    if df.empty or len(df.columns) == 0:
        return None
    df_sorted = sort_dataframe_naturally(df)
    all_cols = [str(c) for c in df_sorted.columns]
    selected_cols = all_cols[:max_cols]
    sliced = df_sorted[selected_cols].iloc[:max_rows]
    clean_rows = sanitize_finite_records(
        [
            {c: _sanitize_table_cell(row[c]) for c in selected_cols}
            for row in sliced.to_dict(orient="records")
        ]
    )
    return {
        "artifact_id": aid,
        "name": name,
        "title": _humanize_name(name),
        "role": role,
        "total_rows": int(len(df_sorted)),
        "total_columns": len(all_cols),
        "truncated_rows": max(0, int(len(df_sorted)) - len(clean_rows)),
        "truncated_columns": max(0, len(all_cols) - len(selected_cols)),
        "columns": selected_cols,
        "rows": clean_rows,
        "csv_url": (
            f"/api/sessions/{quote(session_id, safe='')}/table/{quote(aid, safe='')}?format=csv"
        ),
    }


def _read_table_preview(
    *,
    ops: WorkspaceKernelService,
    session_id: str,
    aid: str,
    name: str,
    role: str,
    max_rows: int = _MAX_PREVIEW_ROWS,
    max_cols: int = _MAX_PREVIEW_COLS,
) -> dict[str, Any] | None:
    try:
        tpath, _ = ops.resolve_artifact(aid, session_id=session_id)
        df = read_tabular_file(tpath)
    except (FileNotFoundError, PermissionError, ValueError, OSError):
        return None
    return _table_preview_from_df(
        df=df,
        aid=aid,
        name=name,
        session_id=session_id,
        role=role,
        max_rows=max_rows,
        max_cols=max_cols,
    )


def _figure_title_from_sources(
    *,
    sidecar: dict[str, Any],
    meta: dict[str, Any],
    plotly_doc: dict[str, Any],
    source_table_name: str | None,
    fallback_name: str,
    plot_id: str,
) -> str:
    for cand in (sidecar.get("title"), meta.get("title")):
        if isinstance(cand, str) and cand.strip():
            s = cand.strip()
            if s != fallback_name and s != plot_id and not s.endswith((".png", ".svg", ".pdf")):
                return s
    layout = plotly_doc.get("layout") if isinstance(plotly_doc, dict) else None
    if isinstance(layout, dict):
        t = layout.get("title")
        t_text = t.get("text") if isinstance(t, dict) else (t if isinstance(t, str) else None)
        if isinstance(t_text, str) and t_text.strip():
            return t_text.strip()
    if source_table_name:
        base = _humanize_name(source_table_name)
        return base
    return _humanize_name(fallback_name)


def _infer_rendered_chart_type(figure: Mapping[str, Any], fallback: str) -> str:
    traces = figure.get("data")
    if not isinstance(traces, list) or not traces:
        return fallback
    first = traces[0] if isinstance(traces[0], Mapping) else {}
    ttype = str(first.get("type") or "")
    mode = str(first.get("mode") or "")
    layout_raw = figure.get("layout")
    layout: Mapping[str, Any] = layout_raw if isinstance(layout_raw, Mapping) else {}
    if ttype in {"scatter", "scattergl"} and "lines" in mode:
        return "line"
    if ttype == "bar":
        return "grouped_bar" if layout.get("barmode") == "group" and len(traces) > 1 else "bar"
    if ttype == "heatmap":
        return "heatmap"
    if ttype == "box":
        return "box"
    return fallback


class StaleFigureHeader(PermissionError):
    """A stored figure does not describe its original DE source."""


def _require_de_header(sidecar: Mapping[str, Any], census: Mapping[str, int]) -> None:
    header = sidecar.get("epistemic_header")
    expected = {
        "observation_count": census["rows"],
        "tested_universe_size": census["estimated"] + census["failed"],
        "n_failed": census["failed"],
    }
    if not isinstance(header, dict) or any(
        type(header.get(key)) is not int or header[key] != value for key, value in expected.items()
    ):
        raise StaleFigureHeader("de_figure_census_mismatch")


def verify_saved_figure(
    ops: WorkspaceKernelService, session_id: str, artifact_id: str, path: Path
) -> None:
    """Never reissue an old plot whose subtitle counted filtered rows as tested."""
    if path.suffix.lower() not in {".png", ".svg", ".pdf"}:
        return
    with ops.ledger.transaction() as conn:
        row = conn.execute(
            "SELECT metadata_json FROM artifacts WHERE session_id=? AND artifact_id=? "
            "AND source_lane='export' AND measurement_class='plot_spec'",
            (session_id, artifact_id),
        ).fetchone()
    if row:
        source = _parse_json_obj(row["metadata_json"])["source_artifact_id"]
        census = ops.verify_display_families(session_id, source)
        if census is not None:
            _require_de_header(read_provenance_sidecar(path), census)


def _de_family_note(census: Mapping[str, int]) -> str:
    eligible = census["estimated"] + census["failed"]
    return (
        f"{census['rows']} rows total, {census['filtered']} prefiltered. "
        f"The BH family included {eligible} eligible features "
        f"({census['estimated']} estimated, {census['failed']} failed)."
    )


def _build_figure_card(
    *,
    session_id: str,
    aid: str,
    rel_path: str,
    fmt_low: str,
    sha: str,
    name: str,
    meta: dict[str, Any],
    resolved_path: Path | None,
    ops: WorkspaceKernelService,
    sha_to_table: dict[str, dict[str, Any]],
    id_to_table: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    sidecar = read_provenance_sidecar(resolved_path) if resolved_path else {}
    plotly_doc = _read_companion_plotly_json(resolved_path) if resolved_path else {}
    if fmt_low == "plotly_json" and resolved_path and not plotly_doc:
        plotly_doc = _read_bounded_json_file(resolved_path, limit=4 * 1024 * 1024)
    require_current(sidecar, meta, plotly_doc)
    hdr = sidecar.get("epistemic_header")
    hdr_obj = hdr if isinstance(hdr, dict) else {}
    plot_id = str(sidecar.get("plot_id") or Path(rel_path).stem or aid)

    src_art_id = str(meta.get("source_artifact_id") or sidecar.get("source_artifact_id") or "")
    data_sha = str(sidecar.get("data_artifact_sha256") or "")
    matched_tbl = (
        id_to_table.get(src_art_id)
        if src_art_id
        else (sha_to_table.get(data_sha) if data_sha else None)
    )
    source_artifact_id = str(matched_tbl["artifact_id"]) if matched_tbl else (src_art_id or None)
    source_table_name = str(matched_tbl["name"]) if matched_tbl else None

    title = _figure_title_from_sources(
        sidecar=sidecar,
        meta=meta,
        plotly_doc=plotly_doc,
        source_table_name=source_table_name,
        fallback_name=name,
        plot_id=plot_id,
    )
    chart_type = str(sidecar.get("chart_type") or meta.get("chart_type") or fmt_low)
    universe = hdr_obj.get("tested_universe_size")
    unit_raw = hdr_obj.get("biological_unit_count", hdr_obj.get("observation_count"))
    unit_val = int(unit_raw) if isinstance(unit_raw, (int, float)) else None
    ev_level = str(hdr_obj.get("evidence_level") or meta.get("evidence_level") or "")
    ep_status = str(hdr_obj.get("epistemic_status") or meta.get("epistemic_status") or "")
    unit_label = (
        "Biological units unverified"
        if unit_val == 0
        else (f"{unit_val} biological units" if unit_val is not None else None)
    )

    source_preview: dict[str, Any] | None = None
    if source_artifact_id and source_table_name:
        src_size = matched_tbl.get("size_bytes") if matched_tbl else None
        if src_size is None or int(src_size) <= _MAX_PREVIEW_TABLE_BYTES:
            source_preview = _read_table_preview(
                ops=ops,
                session_id=session_id,
                aid=source_artifact_id,
                name=source_table_name,
                role="summary",
                max_rows=_MAX_SIDECAR_PREVIEW_ROWS,
                max_cols=_MAX_PREVIEW_COLS,
            )

    caption = str(sidecar.get("caption") or meta.get("caption") or "").strip() or None
    if caption is None and source_preview is not None:
        cols_txt = ", ".join(source_preview["columns"][1:6])
        caption = (
            f"Derived from {source_table_name} ({source_preview['total_rows']} rows"
            + (f"; columns: {cols_txt}" if cols_txt else "")
            + ")."
        )

    census = None
    if matched_tbl and matched_tbl.get("de_family_verified"):
        census = matched_tbl["estimate_census"]
        universe = census["estimated"] + census["failed"]
        caption = f"{caption or ''} {_de_family_note(census)}".strip()
    has_plotly = bool(plotly_doc) or (source_artifact_id is not None)
    sid_q = quote(session_id, safe="")
    aid_q = quote(aid, safe="")
    csv_url = (
        f"/api/sessions/{sid_q}/table/{quote(source_artifact_id, safe='')}?format=csv"
        if source_artifact_id
        else None
    )
    return {
        "artifact_id": aid,
        "plot_id": plot_id,
        "title": title,
        "caption": caption,
        "chart_type": chart_type,
        "format": fmt_low,
        "universe": int(universe) if isinstance(universe, (int, float)) else None,
        "estimate_census": census,
        "unit": unit_val,
        "unit_label": unit_label,
        "evidence_level": ev_level or None,
        "epistemic_status": ep_status or None,
        "figure_sha256": sha,
        "provenance_sha256": str(sidecar.get("provenance_sha256") or "") or None,
        "url": f"/api/sessions/{sid_q}/figures/{aid_q}",
        "plotly_url": f"/api/sessions/{sid_q}/figures/{aid_q}/plotly",
        "plotly_spec_url": f"/api/sessions/{sid_q}/figures/{aid_q}/plotly-spec",
        "has_interactive_plotly": has_plotly,
        "source_artifact_id": source_artifact_id,
        "source_table_name": source_table_name,
        "csv_url": csv_url,
        "source_table_preview": source_preview,
    }


def _resolve_row_dims(
    meta: dict[str, Any],
    fmt_low: str,
    resolved_path: Path | None,
    size_bytes: int | None,
) -> tuple[Any, Any, list[str] | None]:
    n_obs = meta.get("n_obs", meta.get("n_rows"))
    n_vars = meta.get("n_vars")
    cols: list[str] | None = (
        [str(c) for c in meta["columns"]] if isinstance(meta.get("columns"), list) else None
    )
    if fmt_low in _TABULAR_FORMATS and (n_obs is None or cols is None):
        insp_rows, insp_cols = _inspect_tabular_schema(resolved_path, fmt_low, size_bytes)
        if n_obs is None and insp_rows is not None:
            n_obs = insp_rows
        if cols is None and insp_cols is not None:
            cols = insp_cols
    if n_vars is None and cols is not None:
        n_vars = len(cols)
    return n_obs, n_vars, cols


def verified_studio_rows(
    ops: WorkspaceKernelService, session_id: str, rows: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Withhold invalid families and their descendants, retaining the custody diagnostics."""
    visible = []
    failures: dict[str, dict[str, str]] = {}
    for row in rows:
        try:
            census = ops.verify_display_families(session_id, row["artifact_id"])
            if row["format"].lower() in _FIGURE_FORMATS:
                path, _ = ops.resolve_artifact(row["artifact_id"], session_id=session_id)
                verify_saved_figure(ops, session_id, row["artifact_id"], path)
        except StaleFigureHeader as exc:
            aid = row["artifact_id"]
            failures[aid] = {"artifact_id": aid, "hold": str(exc)}
            continue
        except UnverifiedFamily as exc:
            failures[exc.table_id] = {
                "run_id": exc.run_id,
                "table_id": exc.table_id,
                "hold": INVALID_FAMILY,
            }
            continue
        if census is not None:
            row["verified_de_census"] = census
        visible.append(row)
    return visible, list(failures.values())


def _collect_artifact_sections(
    *,
    art_rows: list[Any],
    ops: WorkspaceKernelService,
    session_id: str,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, list[dict[str, Any]]],
    dict[str, dict[str, Any]],
]:
    datasets: list[dict[str, Any]] = []
    inventory: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    pending_figures: list[tuple[Any, dict[str, Any], str, Path | None]] = []
    outputs_by_run: dict[str, list[dict[str, Any]]] = {}
    sha_to_table: dict[str, dict[str, Any]] = {}
    id_to_table: dict[str, dict[str, Any]] = {}
    table_candidates: list[tuple[int, str, str, str, int | None]] = []
    metadata_files: dict[str, dict[str, Any]] = {}
    sid_q = quote(session_id, safe="")

    for r in art_rows:
        aid = str(r["artifact_id"])
        rel_path = str(r["relative_path"])
        fmt = str(r["format"])
        fmt_low = fmt.lower()
        meas_class = str(r["measurement_class"])
        count_1 = bool(int(r["count_1_verified"]))
        source_lane = str(r["source_lane"])
        meta = _parse_json_obj(r["metadata_json"])
        name = Path(rel_path).name or aid
        resolved_path, disk_size = _stat_workspace_file(ops, rel_path)
        if source_lane != "intake":
            resolved_path, _ = ops.resolve_artifact(aid, session_id=session_id)
        meta_bytes = meta.get("bytes")
        size_bytes = (
            disk_size
            if disk_size is not None
            else (int(meta_bytes) if isinstance(meta_bytes, (int, float)) else None)
        )
        run_id = r["producer_run_id"]
        role = _classify_artifact_role(source_lane, meas_class, fmt_low)
        n_obs, n_vars, cols = _resolve_row_dims(meta, fmt_low, resolved_path, size_bytes)

        inv_item = {
            "artifact_id": aid,
            "name": name,
            "relative_path": rel_path,
            "format": fmt,
            "role": role,
            "run_id": run_id,
            "measurement_class": meas_class,
            "count_1_verified": count_1,
            "source_lane": source_lane,
            "size_bytes": size_bytes,
            "sha256": str(r["sha256"]),
            "created_at": str(r["created_at"]),
        }
        inventory.append(inv_item)
        if run_id is not None:
            outputs_by_run.setdefault(run_id, []).append(
                {
                    "artifact_id": aid,
                    "name": name,
                    "format": fmt_low,
                    "role": role,
                    "size_bytes": size_bytes,
                    "sha256": str(r["sha256"]),
                }
            )

        if source_lane == "intake":
            datasets.append(
                {
                    "artifact_id": aid,
                    "name": name,
                    "format": fmt.upper(),
                    "n_obs": int(n_obs) if isinstance(n_obs, (int, float)) else None,
                    "n_vars": int(n_vars) if isinstance(n_vars, (int, float)) else None,
                    "selected_layer": (
                        str(meta["selected_layer"]) if meta.get("selected_layer") else None
                    ),
                    "representation": _representation_label(
                        measurement_class=meas_class,
                        count_1_verified=count_1,
                        fmt=fmt,
                        meta=meta,
                        name=name,
                    ),
                    "measurement_class": meas_class,
                    "count_1_verified": count_1,
                    "size_bytes": size_bytes,
                    "sha256": str(r["sha256"]),
                }
            )

        if meas_class == "plot_spec" or fmt_low in _FIGURE_FORMATS:
            pending_figures.append((r, meta, name, resolved_path))

        if source_lane != "intake" and fmt_low in _TABULAR_FORMATS:
            is_de = is_de_result_columns(cols or ())
            t_role, prio = _classify_table_role(name, is_de)
            tbl_item = {
                "artifact_id": aid,
                "name": name,
                "title": _humanize_name(name),
                "format": fmt_low,
                "role": t_role,
                "run_id": run_id,
                "is_de_table": is_de,
                "estimate_census": r.get("verified_de_census", meta.get("estimate_census")),
                "de_family_verified": "verified_de_census" in r,
                "n_rows": int(n_obs) if isinstance(n_obs, (int, float)) else None,
                "n_columns": len(cols) if cols is not None else None,
                "columns": cols,
                "size_bytes": size_bytes,
                "sha256": str(r["sha256"]),
                "csv_url": f"/api/sessions/{sid_q}/table/{quote(aid, safe='')}?format=csv",
            }
            tables.append(tbl_item)
            sha_to_table[str(r["sha256"])] = tbl_item
            id_to_table[aid] = tbl_item
            table_candidates.append((prio, name.casefold(), aid, name, size_bytes))

        if source_lane != "intake" and fmt_low == "json" and resolved_path is not None:
            doc = _read_bounded_json_file(resolved_path, limit=_MAX_SUMMARY_JSON_BYTES)
            if doc:
                require_current(doc)
                metadata_files[name.casefold()] = {"artifact_id": aid, "name": name, "doc": doc}

    datasets.sort(key=lambda d: natural_sort_key(str(d["name"])))
    tables.sort(
        key=lambda t: (
            _classify_table_role(str(t["name"]), bool(t["is_de_table"]))[1],
            str(t["name"]).casefold(),
        )
    )

    figures = [
        _build_figure_card(
            session_id=session_id,
            aid=str(r["artifact_id"]),
            rel_path=str(r["relative_path"]),
            fmt_low=str(r["format"]).lower(),
            sha=str(r["sha256"]),
            name=name,
            meta=meta,
            resolved_path=resolved_path,
            ops=ops,
            sha_to_table=sha_to_table,
            id_to_table=id_to_table,
        )
        for r, meta, name, resolved_path in pending_figures
    ]

    table_previews: list[dict[str, Any]] = []
    for _prio, _low, aid, name, size_bytes in sorted(table_candidates):
        if len(table_previews) >= _MAX_PREVIEW_TABLES:
            break
        if size_bytes is not None and size_bytes > _MAX_PREVIEW_TABLE_BYTES:
            continue
        t_role = str(id_to_table[aid]["role"])
        prev = _read_table_preview(ops=ops, session_id=session_id, aid=aid, name=name, role=t_role)
        if prev is not None:
            table_previews.append(prev)

    return datasets, inventory, figures, tables, table_previews, outputs_by_run, metadata_files


def _categorize_finding(label: str, detail: str) -> str:
    low = f"{label} {detail}".casefold()
    if any(k in low for k in ("scope", "claim", "rank deficient", "unverified")):
        return "scope"
    if any(k in low for k in ("matched", "sensitivity", "omission", "lodo", "crude")):
        return "sensitivity"
    if any(k in low for k in ("composition", "split", "share", "within label")):
        return "composition"
    if any(k in low for k in ("median", "depth", "detected genes", "qc", "counts")):
        return "qc"
    return "primary"


def _format_headline_value(raw: str) -> str:
    return _STAGE_TREND_SEP_RE.sub(" → ", raw.strip())


def _extract_findings_and_verification(
    *,
    tables: list[dict[str, Any]],
    ops: WorkspaceKernelService,
    session_id: str,
    evidence_tier: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    key_findings: list[dict[str, Any]] = []
    verification_checks: list[dict[str, Any]] = []

    findings_tbl = next((t for t in tables if t["role"] == "findings"), None)
    if findings_tbl is not None:
        try:
            fpath, _ = ops.resolve_artifact(str(findings_tbl["artifact_id"]), session_id=session_id)
            fdf = read_tabular_file(fpath)
            cols_l = {str(c).casefold(): str(c) for c in fdf.columns}
            c_lbl = cols_l.get("finding") or cols_l.get("metric") or cols_l.get("label")
            c_val = cols_l.get("observed_value") or cols_l.get("value") or cols_l.get("estimate")
            c_det = cols_l.get("interpretation") or cols_l.get("detail") or cols_l.get("notes")
            if c_lbl and c_val:
                for idx, row in enumerate(fdf.iloc[:24].to_dict(orient="records")):
                    lbl = str(row.get(c_lbl) or "").strip()
                    val = _format_headline_value(str(row.get(c_val) or "").strip())
                    det = str(row.get(c_det) or "").strip() if c_det else ""
                    if lbl and val:
                        key_findings.append(
                            {
                                "id": f"finding-{idx + 1}",
                                "label": lbl,
                                "headline_value": val,
                                "detail": det,
                                "category": _categorize_finding(lbl, det),
                                "evidence_level": evidence_tier,
                                "source_artifact_id": str(findings_tbl["artifact_id"]),
                                "source_run_id": findings_tbl["run_id"],
                            }
                        )
        except PermissionError:
            raise
        except Exception:
            pass

    if not key_findings:
        key_findings = _synthesize_fallback_findings(
            tables=tables, ops=ops, session_id=session_id, evidence_tier=evidence_tier
        )

    ver_tbl = next((t for t in tables if t["role"] == "verification"), None)
    if ver_tbl is not None:
        try:
            vpath, _ = ops.resolve_artifact(str(ver_tbl["artifact_id"]), session_id=session_id)
            vdf = read_tabular_file(vpath)
            cols_l = {str(c).casefold(): str(c) for c in vdf.columns}
            c_chk = cols_l.get("check") or cols_l.get("name")
            c_out = cols_l.get("outcome") or cols_l.get("status")
            c_det = cols_l.get("detail") or cols_l.get("message")
            if c_chk and c_out:
                for row in vdf.iloc[:32].to_dict(orient="records"):
                    chk = str(row.get(c_chk) or "").strip()
                    out = str(row.get(c_out) or "").strip()
                    det = str(row.get(c_det) or "").strip() if c_det else ""
                    if chk:
                        verification_checks.append(
                            {
                                "check": chk,
                                "outcome": out,
                                "detail": det,
                                "source_artifact_id": str(ver_tbl["artifact_id"]),
                            }
                        )
        except PermissionError:
            raise
        except Exception:
            pass

    return key_findings, verification_checks


def _synthesize_fallback_findings(
    *,
    tables: list[dict[str, Any]],
    ops: WorkspaceKernelService,
    session_id: str,
    evidence_tier: str,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    de_tbl = next(
        (t for t in tables if t.get("de_family_verified") and t["estimate_census"]["estimated"]),
        None,
    )
    if de_tbl is not None:
        try:
            dpath, _ = ops.resolve_artifact(str(de_tbl["artifact_id"]), session_id=session_id)
            df = read_tabular_file(dpath)
            if "q_value" in df.columns:
                top = df.loc[estimate_mask(df)].sort_values("q_value", ascending=True).iloc[:4]
                for idx, row in enumerate(top.to_dict(orient="records")):
                    feat = str(row.get("feature_id") or "")
                    eff = row.get("effect")
                    qv = row.get("q_value")
                    if feat and isinstance(eff, (int, float)) and math.isfinite(float(eff)):
                        q_txt = (
                            f"q={float(qv):.3g}"
                            if isinstance(qv, (int, float)) and math.isfinite(float(qv))
                            else "q=NA"
                        )
                        findings.append(
                            {
                                "id": f"de-{idx + 1}",
                                "label": feat,
                                "headline_value": f"effect {float(eff):+.2f} ({q_txt})",
                                "detail": (
                                    f"Top ranked feature from {de_tbl['name']}. "
                                    + _de_family_note(de_tbl["estimate_census"])
                                ),
                                "estimate_census": de_tbl["estimate_census"],
                                "category": "primary",
                                "evidence_level": evidence_tier,
                                "source_artifact_id": str(de_tbl["artifact_id"]),
                                "source_run_id": de_tbl["run_id"],
                            }
                        )
        except PermissionError:
            raise
        except Exception:
            pass
    return findings


def _process_plans_and_runs(
    plan_rows: list[Any],
    run_rows: list[Any],
    outputs_by_run: dict[str, list[dict[str, Any]]],
    session_id: str,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    run_by_plan: dict[str, Any] = {}
    for r in run_rows:
        run_by_plan[str(r["plan_id"])] = r

    methods: list[dict[str, Any]] = []
    plan_meta_by_id: dict[str, dict[str, Any]] = {}
    for idx, r in enumerate(plan_rows, start=1):
        pid = str(r["plan_id"])
        plan_obj = _parse_json_obj(r["plan_json"])
        code_sha = plan_obj.get("code_sha256")
        raw_params = plan_obj.get("parameters")
        params = raw_params if isinstance(raw_params, dict) else {}
        inline_code = plan_obj.get("inline_code")
        inline_str = (
            str(inline_code) if isinstance(inline_code, str) and inline_code.strip() else None
        )
        code_truncated = bool(inline_str and len(inline_str) > _MAX_INLINE_CODE_PREVIEW_CHARS)
        code_preview = inline_str[:_MAX_INLINE_CODE_PREVIEW_CHARS] if inline_str else None
        raw_inputs = plan_obj.get("input_artifact_ids")
        input_ids = [str(x) for x in raw_inputs] if isinstance(raw_inputs, list) else []
        step_name = str(plan_obj.get("step_name") or "").strip() or _extract_code_title(
            inline_str, str(r["kernel_id"])
        )
        branch_id = str(r["branch_id"]) if "branch_id" in r.keys() else f"{session_id}:main"
        parent_run_id = str(plan_obj["parent_run_id"]) if plan_obj.get("parent_run_id") else None
        rrow = run_by_plan.get(pid)
        run_id = str(rrow["run_id"]) if rrow is not None else None
        run_status = str(rrow["status"]) if rrow is not None else None
        run_err = None
        if rrow is not None:
            rec_obj = _parse_json_obj(rrow["receipt_json"])
            raw_err = rec_obj.get("error")
            if isinstance(raw_err, str) and raw_err.strip():
                run_err = str(raw_err).splitlines()[-1][:240]
        is_failed = run_status in {"failed", "cancelled"}
        out_arts = outputs_by_run.get(run_id, []) if run_id else []
        method_item = {
            "step_index": idx,
            "step_name": step_name,
            "plan_id": pid,
            "branch_id": branch_id,
            "parent_run_id": parent_run_id,
            "aim_id": str(r["aim_id"]) if r["aim_id"] is not None else None,
            "kernel_id": str(r["kernel_id"]),
            "purpose": str(r["purpose"]),
            "execution_lane": str(r["execution_lane"]),
            "language": str(plan_obj.get("language") or "python"),
            "calibration_status": str(r["calibration_status"]),
            "plan_sha256": str(r["plan_sha256"]),
            "code_sha256": str(code_sha) if isinstance(code_sha, str) and code_sha else None,
            "parameters": params,
            "input_artifact_ids": input_ids,
            "output_artifacts": out_arts,
            "inline_code_preview": code_preview,
            "inline_code_truncated": code_truncated,
            "run_id": run_id,
            "run_status": run_status,
            "run_error": run_err,
            "is_failed_attempt": is_failed,
            "replay_hint": (
                "devharness verify ledger --workspace <WORKSPACE> && "
                "devharness verify dag --workspace <WORKSPACE>"
            ),
            "created_at": str(r["created_at"]),
        }
        methods.append(method_item)
        plan_meta_by_id[pid] = method_item

    runs: list[dict[str, Any]] = []
    primary_runs: list[dict[str, Any]] = []
    execution_diagnostics: list[dict[str, Any]] = []
    for idx, r in enumerate(run_rows, start=1):
        rid = str(r["run_id"])
        pid = str(r["plan_id"])
        pmeta = plan_meta_by_id.get(pid, {})
        rec_obj = _parse_json_obj(r["receipt_json"])
        raw_err = rec_obj.get("error")
        err_line = (
            str(raw_err).splitlines()[-1][:240]
            if isinstance(raw_err, str) and raw_err.strip()
            else None
        )
        status = str(r["status"])
        is_failed = status in {"failed", "cancelled"}
        run_item = {
            "step_index": int(pmeta.get("step_index") or idx),
            "step_name": str(pmeta.get("step_name") or f"Step {idx}"),
            "run_id": rid,
            "plan_id": pid,
            "branch_id": str(pmeta.get("branch_id") or f"{session_id}:main"),
            "parent_run_id": pmeta.get("parent_run_id"),
            "aim_id": pmeta.get("aim_id"),
            "kernel_id": str(pmeta.get("kernel_id") or ""),
            "status": status,
            "backend": str(r["backend"]),
            "evidence_tier": str(r["evidence_tier"]),
            "receipt_sha256": str(r["receipt_sha256"]) if r["receipt_sha256"] else None,
            "error": err_line,
            "is_failed_attempt": is_failed,
            "input_artifact_ids": list(pmeta.get("input_artifact_ids") or []),
            "output_artifact_ids": [str(o["artifact_id"]) for o in outputs_by_run.get(rid, [])],
            "created_at": str(r["created_at"]),
            "updated_at": str(r["updated_at"]),
        }
        runs.append(run_item)
        if status == "completed":
            primary_runs.append(run_item)
        elif is_failed:
            execution_diagnostics.append(run_item)
    return methods, runs, primary_runs, execution_diagnostics


def _process_reviews_and_tier(
    *,
    review_rows: list[Any],
    aims: list[dict[str, Any]],
    abstained_aims: list[dict[str, Any]],
    completed_runs: list[dict[str, Any]],
    stopping: dict[str, Any],
    unmet_gates: list[str],
) -> tuple[list[dict[str, Any]], str, str, str, str, bool]:
    require_current(aims, completed_runs, [dict(row) for row in review_rows])
    reviews: list[dict[str, Any]] = []
    for r in review_rows:
        rep_obj = _parse_json_obj(r["report_json"])
        require_current(rep_obj)
        raw_holds = rep_obj.get("holds")
        holds = [str(h) for h in raw_holds] if isinstance(raw_holds, list) else []
        for h in holds:
            if h not in unmet_gates:
                unmet_gates.append(h)
        reviews.append(
            {
                "review_id": str(r["review_id"]),
                "aim_id": str(r["aim_id"]),
                "run_id": str(r["run_id"]) if r["run_id"] is not None else None,
                "verdict": str(r["verdict"]),
                "claim_tier": str(r["claim_tier"]),
                "stale": bool(int(r["stale"])),
                "holds": holds,
                "estimate_census": rep_obj.get("estimate_census"),
                "report_sha256": str(r["report_sha256"]),
                "created_at": str(r["created_at"]),
            }
        )

    sealed_aims = [
        a for a in aims if a["epistemic_state"] == "E6" and a.get("current_authority") is not False
    ]
    if sealed_aims:
        outcome = "Completed"
        best_tier = max(
            (a["claim_tier"] for a in sealed_aims if a["claim_tier"] in _TIER_RANK),
            key=lambda t: _TIER_RANK[t],
            default="none",
        )
        provisional = False
    elif aims and len(abstained_aims) == len(aims):
        outcome = "Abstained"
        best_tier = "none"
        provisional = False
    else:
        outcome = "In Progress"
        best_tier = max(
            (r["evidence_tier"] for r in completed_runs if r["evidence_tier"] in _TIER_RANK),
            key=lambda t: _TIER_RANK[t],
            default="none",
        )
        provisional = best_tier != "none"

    if best_tier not in _TIER_LABELS:
        best_tier = "none"
    ev_label = _TIER_LABELS[best_tier]
    tier_readable = _TIER_READABLE_LABELS[best_tier]
    if provisional and best_tier != "none":
        ev_label = f"{ev_label} (provisional)"
        tier_readable = f"{tier_readable} · provisional"

    for reason in stopping.get("reasons", []) if isinstance(stopping, dict) else []:
        rs = str(reason)
        if rs and rs not in unmet_gates:
            unmet_gates.append(rs)

    return reviews, outcome, best_tier, ev_label, tier_readable, provisional


def _build_evidence_ladder(best_tier: str) -> list[dict[str, Any]]:
    return [
        {
            "tier": "L1",
            "label": "Exploratory (L1 of 4)",
            "description": (
                "Execution and custody verified via SHA-256 receipts; descriptive or "
                "uncalibrated exploratory evidence."
            ),
            "current": best_tier == "L1",
            "representable": True,
        },
        {
            "tier": "L2",
            "label": "Calibrated (L2 of 4)",
            "description": ("Historical only. V2 calibration cannot authorize a new L2 claim."),
            "current": False,
            "representable": False,
        },
        {
            "tier": "L3",
            "label": "Corroborated (L3 of 4)",
            "description": (
                "Historical only. Cohort comparisons are diagnostic and cannot grant L3."
            ),
            "current": False,
            "representable": False,
        },
        {
            "tier": "L4",
            "label": "Clinical validation (L4 of 4)",
            "description": (
                "Structurally unrepresentable in DevHarness V2 (clinical_release_allowed = false "
                "permanently)."
            ),
            "current": False,
            "representable": False,
        },
    ]


def _fetch_workflow_rows(
    conn: Any,
    session_id: str,
) -> tuple[list[Any], list[Any], list[Any], list[Any], list[Any]]:
    branch_rows = conn.execute(
        "SELECT branch_id, parent_branch_id, title, status, created_at "
        "FROM branches WHERE session_id = ? ORDER BY created_at ASC, branch_id ASC",
        (session_id,),
    ).fetchall()
    lineage_rows = conn.execute(
        "SELECT l.parent_artifact_id, l.child_artifact_id, l.relation, a.count_1_verified "
        "FROM artifact_lineage l JOIN artifacts a ON l.child_artifact_id = a.artifact_id "
        "WHERE a.session_id = ? ORDER BY l.rowid ASC",
        (session_id,),
    ).fetchall()
    dep_rows = conn.execute(
        "SELECT source_kind, source_id, target_kind, target_id, edge_use "
        "FROM dependency_edges WHERE session_id = ? ORDER BY rowid ASC",
        (session_id,),
    ).fetchall()
    trans_rows = conn.execute(
        "SELECT seq, payload_json, created_at FROM events "
        "WHERE session_id = ? AND kind = 'epistemic_transition' ORDER BY seq ASC",
        (session_id,),
    ).fetchall()
    bt_rows = conn.execute(
        "SELECT kind, payload_json, created_at FROM events "
        "WHERE session_id = ? AND kind IN ('branch_created', 'branch_retired', "
        "'branch_backtrack', 'branch_backtracked', 'epistemic_invalidation') ORDER BY seq ASC",
        (session_id,),
    ).fetchall()
    return branch_rows, lineage_rows, dep_rows, trans_rows, bt_rows


def _build_workflow_structures(
    *,
    session_id: str,
    branch_rows: list[Any],
    lineage_rows: list[Any],
    dep_rows: list[Any],
    trans_rows: list[Any],
    bt_rows: list[Any],
    aims: list[dict[str, Any]],
    methods: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    inventory: list[dict[str, Any]],
    dead_ends: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    aims_by_branch: dict[str, list[str]] = {}
    for aim in aims:
        bid = str(aim.get("branch_id") or f"{session_id}:main")
        aims_by_branch.setdefault(bid, []).append(str(aim["aim_id"]))
    runs_by_branch: dict[str, list[str]] = {}
    for run in runs:
        bid = str(run.get("branch_id") or f"{session_id}:main")
        runs_by_branch.setdefault(bid, []).append(str(run["run_id"]))

    branches = [
        {
            "branch_id": str(br["branch_id"]),
            "parent_branch_id": (
                str(br["parent_branch_id"]) if br["parent_branch_id"] is not None else None
            ),
            "title": str(br["title"]),
            "status": str(br["status"]),
            "created_at": str(br["created_at"]),
            "is_main": str(br["branch_id"]) == f"{session_id}:main",
            "aim_ids": aims_by_branch.get(str(br["branch_id"]), []),
            "run_ids": runs_by_branch.get(str(br["branch_id"]), []),
        }
        for br in branch_rows
    ]

    transitions: list[dict[str, Any]] = []
    for tr in trans_rows:
        pay = _parse_json_obj(tr["payload_json"])
        transitions.append(
            {
                "seq": int(tr["seq"]),
                "aim_id": str(pay.get("aim_id") or ""),
                "from_state": str(pay.get("from_state") or ""),
                "to_state": str(pay.get("to_state") or ""),
                "claim_tier": str(pay.get("claim_tier") or "none"),
                "disposition": str(pay.get("disposition") or ""),
                "reason": str(pay.get("reason") or ""),
                "run_id": str(pay["run_id"]) if pay.get("run_id") else None,
                "review_id": str(pay["review_id"]) if pay.get("review_id") else None,
                "created_at": str(tr["created_at"]),
            }
        )

    backtracks: list[dict[str, Any]] = []
    seen_bt_pairs: dict[tuple[str | None, str], int] = {}
    for ev in bt_rows:
        pay = _parse_json_obj(ev["payload_json"])
        kind = str(ev["kind"])
        entry: dict[str, Any] | None = None
        if kind in {"branch_backtrack", "branch_backtracked"}:
            src_bid = str(pay.get("source_branch_id") or pay.get("parent_branch_id") or "") or None
            new_bid = str(pay.get("new_branch_id") or pay.get("branch_id") or "")
            entry = {
                "branch_id": new_bid,
                "new_branch_id": new_bid,
                "parent_branch_id": src_bid,
                "source_branch_id": src_bid,
                "title": str(pay.get("title") or "Branch backtrack"),
                "reason": str(pay.get("reason") or "Backtracked investigation path"),
                "from_run_id": str(pay["from_run_id"]) if pay.get("from_run_id") else None,
                "backtrack_trigger": (
                    str(pay["backtrack_trigger"]) if pay.get("backtrack_trigger") else None
                ),
                "failed_run_id": str(pay["failed_run_id"]) if pay.get("failed_run_id") else None,
                "defect_code": str(pay["defect_code"]) if pay.get("defect_code") else None,
                "created_at": str(ev["created_at"]),
            }
        elif kind == "branch_retired" and pay.get("superseded_by_branch_id"):
            src_bid = str(pay.get("branch_id") or "") or None
            new_bid = str(pay.get("superseded_by_branch_id") or "")
            entry = {
                "branch_id": new_bid,
                "new_branch_id": new_bid,
                "parent_branch_id": src_bid,
                "source_branch_id": src_bid,
                "title": "Branch superseded",
                "reason": str(pay.get("reason") or "Superseded by backtrack branch"),
                "created_at": str(ev["created_at"]),
            }
        elif kind == "branch_created" and pay.get("parent_branch_id"):
            src_bid = str(pay.get("parent_branch_id") or "") or None
            new_bid = str(pay.get("branch_id") or "")
            raw_from_run = pay.get("from_run_id") or pay.get("fork_from_run_id")
            entry = {
                "branch_id": new_bid,
                "new_branch_id": new_bid,
                "parent_branch_id": src_bid,
                "source_branch_id": src_bid,
                "title": str(pay.get("title") or "Branch"),
                "reason": str(pay.get("reason") or "Branched from parent investigation path"),
                "from_run_id": str(raw_from_run) if raw_from_run else None,
                "created_at": str(ev["created_at"]),
            }
        elif kind == "epistemic_invalidation":
            backtracks.append(
                {
                    "branch_id": str(pay.get("branch_id") or f"{session_id}:main"),
                    "parent_branch_id": None,
                    "title": "Epistemic backtrack / invalidation",
                    "reason": str(pay.get("reason") or ""),
                    "created_at": str(ev["created_at"]),
                }
            )
        if entry is not None:
            pair = (entry.get("source_branch_id"), str(entry.get("new_branch_id") or ""))
            if pair in seen_bt_pairs:
                if kind in {"branch_backtrack", "branch_backtracked", "branch_retired"}:
                    prev_entry = backtracks[seen_bt_pairs[pair]]
                    if entry.get("from_run_id") is None and prev_entry.get("from_run_id"):
                        entry["from_run_id"] = prev_entry["from_run_id"]
                    backtracks[seen_bt_pairs[pair]] = entry
            else:
                seen_bt_pairs[pair] = len(backtracks)
                backtracks.append(entry)

    steps = [
        {
            "step_index": int(r["step_index"]),
            "run_id": str(r["run_id"]),
            "plan_id": str(r["plan_id"]),
            "step_name": str(r["step_name"]),
            "branch_id": str(r["branch_id"]),
            "parent_run_id": r["parent_run_id"],
            "aim_id": r["aim_id"],
            "kernel_id": str(r["kernel_id"]),
            "execution_lane": str(
                next(
                    (m["execution_lane"] for m in methods if m["plan_id"] == r["plan_id"]),
                    "tier1_curated",
                )
            ),
            "purpose": str(
                next(
                    (m["purpose"] for m in methods if m["plan_id"] == r["plan_id"]),
                    "exploratory",
                )
            ),
            "status": str(r["status"]),
            "evidence_tier": str(r["evidence_tier"]),
            "is_failed_attempt": bool(r["is_failed_attempt"]),
            "input_artifact_ids": list(r["input_artifact_ids"]),
            "output_artifact_ids": list(r["output_artifact_ids"]),
            "code_sha256": next(
                (m["code_sha256"] for m in methods if m["plan_id"] == r["plan_id"]),
                None,
            ),
            "receipt_sha256": r["receipt_sha256"],
            "error": r["error"],
            "created_at": str(r["created_at"]),
        }
        for r in runs
    ]

    visible = {item["artifact_id"] for item in inventory}
    lineage_edges = [
        {
            "parent_artifact_id": str(lr["parent_artifact_id"]),
            "child_artifact_id": str(lr["child_artifact_id"]),
            "relation": str(lr["relation"]),
            "count_1_verified": bool(int(lr["count_1_verified"])),
        }
        for lr in lineage_rows
        if lr["child_artifact_id"] in visible and lr["parent_artifact_id"] in visible
    ]
    dependency_edges = [
        {
            "source_kind": str(dr["source_kind"]),
            "source_id": str(dr["source_id"]),
            "target_kind": str(dr["target_kind"]),
            "target_id": str(dr["target_id"]),
            "edge_use": str(dr["edge_use"]),
        }
        for dr in dep_rows
        if (dr["source_kind"] != "artifact" or dr["source_id"] in visible)
        and (dr["target_kind"] != "artifact" or dr["target_id"] in visible)
    ]
    workflow_graph = {
        "steps": steps,
        "lineage_edges": lineage_edges,
        "dependency_edges": dependency_edges,
        "transitions": transitions,
        "backtracks": backtracks,
        "dead_ends": dead_ends,
    }
    return branches, workflow_graph


def _resolve_scope_note(
    summary_doc: dict[str, Any],
    key_findings: list[dict[str, Any]],
    unmet_gates: list[str],
) -> str | None:
    scope_note = str(summary_doc.get("scope") or "").strip()
    if scope_note:
        return scope_note
    scope_finding = next((f for f in key_findings if f["category"] == "scope"), None)
    if scope_finding is not None:
        detail = str(scope_finding.get("detail") or scope_finding.get("headline_value") or "")
        if detail.strip():
            return detail.strip()
    return unmet_gates[0] if unmet_gates else None


def _build_executive_summary(
    *,
    headline: str,
    outcome: str,
    key_findings: list[dict[str, Any]],
    metadata_files: dict[str, dict[str, Any]],
    transitions: list[dict[str, Any]],
    unmet_gates: list[str],
    design_details: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    summary_doc: dict[str, Any] = {}
    for fname, entry in metadata_files.items():
        if "summary" in fname and isinstance(entry.get("doc"), dict):
            summary_doc = entry["doc"]
            break
    for k in (
        "stage_labels",
        "shared_features",
        "programs",
        "marker_identity",
        "whole_feature_universe",
        "measurement",
        "relative_depth",
        "scope",
        "specification",
    ):
        if k in summary_doc and k not in design_details:
            design_details[k] = summary_doc[k]

    seal_summary = next(
        (
            str(t["reason"])
            for t in reversed(transitions)
            if t["to_state"] == "E6" and str(t["reason"]).strip()
        ),
        None,
    )
    scope_note = _resolve_scope_note(summary_doc, key_findings, unmet_gates)
    spec_note = str(summary_doc.get("specification") or "").strip() or None

    primary = [f for f in key_findings if f["category"] == "primary"][:3]
    if primary:
        lead_parts = [f"{f['label']}: {f['headline_value']}" for f in primary]
        lead = "; ".join(lead_parts) + "."
        sens = [f for f in key_findings if f["category"] in {"sensitivity", "composition"}][:1]
        if sens:
            lead = f"{lead} {sens[0]['label']}: {sens[0]['headline_value']} ({sens[0]['detail']})"
    elif outcome == "Abstained" and unmet_gates:
        lead = f"Analysis abstained due to unmet validity gates: {unmet_gates[0]}"
    else:
        lead = headline

    competing: list[str] = []
    for f in key_findings:
        if f["category"] in {"sensitivity", "composition", "qc", "scope"}:
            entry_txt = f"{f['label']} ({f['headline_value']}): {f['detail']}".strip()
            if entry_txt not in competing:
                competing.append(entry_txt)
    for gate in unmet_gates:
        if gate not in competing:
            competing.append(gate)

    return (
        {
            "lead": lead,
            "scope_note": scope_note,
            "specification_note": spec_note,
            "seal_summary": seal_summary,
        },
        competing,
    )


def build_session_report(
    *,
    policy: WorkspacePolicy,
    ledger: CustodyLedger,
    dag: ExecutionDAG,
    ops: WorkspaceKernelService,
    session_id: str,
    read_only: bool,
    scrub_fn: Callable[[Any], Any],
) -> dict[str, Any]:
    """Assemble a custody-verified report payload for a Studio session."""
    with ledger.transaction() as conn:
        srow = conn.execute(
            "SELECT session_id, title, workspace_mode, revision, created_at, updated_at "
            "FROM sessions WHERE session_id = ? AND session_id != '_workspace'",
            (session_id,),
        ).fetchone()
        if srow is None:
            raise KeyError(f"Unknown session: {session_id}")

        if retired_session(conn, session_id):
            raise PermissionError(RETIRED_AUTHORITY)
        aim_rows = conn.execute(
            "SELECT aim_id, branch_id, kind, question, estimand, claim_type, epistemic_state, "
            "claim_tier, disposition, definition_json, outcome_json "
            "FROM aims WHERE session_id = ? ORDER BY rowid ASC",
            (session_id,),
        ).fetchall()
        art_rows = conn.execute(
            "SELECT artifact_id, relative_path, sha256, format, measurement_class, "
            "count_1_verified, source_lane, metadata_json, created_at "
            "FROM artifacts WHERE session_id = ? ORDER BY created_at ASC, artifact_id ASC",
            (session_id,),
        ).fetchall()
        withdrawn = compute_withdrawals(conn, session_id)
        visible_artifacts = current_artifact_rows(conn, art_rows)
        plan_rows = conn.execute(
            "SELECT plan_id, aim_id, branch_id, kernel_id, purpose, execution_lane, "
            "calibration_status, plan_json, plan_sha256, created_at "
            "FROM plans WHERE session_id = ? ORDER BY created_at ASC, rowid ASC",
            (session_id,),
        ).fetchall()
        run_rows = conn.execute(
            "SELECT run_id, plan_id, status, backend, evidence_tier, receipt_json, "
            "receipt_sha256, created_at, updated_at "
            "FROM runs WHERE session_id = ? ORDER BY created_at ASC, rowid ASC",
            (session_id,),
        ).fetchall()
        review_rows = conn.execute(
            "SELECT review_id, aim_id, run_id, verdict, claim_tier, stale, report_json, "
            "report_sha256, created_at "
            "FROM critic_reviews WHERE session_id = ? ORDER BY created_at DESC",
            (session_id,),
        ).fetchall()
        approval_rows = conn.execute(
            "SELECT a.approval_id, a.plan_id, a.signer_id, a.role, a.key_id, a.verified_at "
            "FROM approvals a JOIN plans p ON a.plan_id = p.plan_id "
            "WHERE p.session_id = ? ORDER BY a.verified_at DESC",
            (session_id,),
        ).fetchall()
        citations = _extract_literature_citations(conn, session_id)
        branch_rows, lineage_rows, dep_rows, trans_rows, bt_rows = _fetch_workflow_rows(
            conn, session_id
        )

    visible_artifacts, family_holds = verified_studio_rows(ops, session_id, visible_artifacts)
    aims, abstained_aims, unmet_gates, design_summary, headline, design_details = _process_aim_rows(
        aim_rows, session_title=str(srow["title"] or session_id)
    )
    (
        datasets,
        inventory,
        figures,
        tables,
        table_previews,
        outputs_by_run,
        metadata_files,
    ) = _collect_artifact_sections(art_rows=visible_artifacts, ops=ops, session_id=session_id)

    methods, runs, primary_runs, execution_diagnostics = _process_plans_and_runs(
        plan_rows, run_rows, outputs_by_run, session_id
    )
    if withdrawn:
        unmet_gates.append(WITHDRAWN)
        mark_withdrawn([*methods, *runs], withdrawn)
        primary_runs = [r for r in primary_runs if ("run", r["run_id"]) not in withdrawn]
    forking_paths_audit = ops.audit_forking_paths(session_id)
    dead_ends = ops.project_dead_ends(session_id)
    branches, workflow_graph = _build_workflow_structures(
        session_id=session_id,
        branch_rows=branch_rows,
        lineage_rows=lineage_rows,
        dep_rows=dep_rows,
        trans_rows=trans_rows,
        bt_rows=bt_rows,
        aims=aims,
        methods=methods,
        runs=runs,
        inventory=inventory,
        dead_ends=dead_ends,
    )

    stopping = evaluate_stopping(ledger, session_id=session_id)
    mark_withdrawn_seals(aims, stopping, withdrawn)
    ok_chain, n_events, head_sha = ledger.verify_chain()
    ok_dag, n_nodes = dag.verify_root()

    expr_datasets = [d for d in datasets if d["measurement_class"] != "metadata_only"]
    subtitle_datasets = [str(d["name"]) for d in (expr_datasets if expr_datasets else datasets)]

    reviews, outcome, best_tier, ev_label, tier_readable, provisional = _process_reviews_and_tier(
        review_rows=review_rows,
        aims=aims,
        abstained_aims=abstained_aims,
        completed_runs=primary_runs,
        stopping=stopping,
        unmet_gates=unmet_gates,
    )
    mark_withdrawn(reviews, withdrawn)
    key_findings, verification_checks = _extract_findings_and_verification(
        tables=[t for t in tables if t["run_id"]],
        ops=ops,
        session_id=session_id,
        evidence_tier=best_tier,
    )
    for failure in family_holds:
        if failure["hold"] not in unmet_gates:
            unmet_gates.append(failure["hold"])
    de_tables = [t for t in tables if t.get("de_family_verified")]
    no_estimates = bool(de_tables) and all(
        (t.get("estimate_census") or {}).get("estimated") == 0 for t in de_tables
    )
    if no_estimates:
        key_findings = []
        if NO_ESTIMATE not in unmet_gates:
            unmet_gates.append(NO_ESTIMATE)
    executive_summary, competing_explanations = _build_executive_summary(
        headline=headline,
        outcome=outcome,
        key_findings=key_findings,
        metadata_files=metadata_files,
        transitions=[
            t
            for t in workflow_graph["transitions"]
            if ("run", t["run_id"]) not in withdrawn
            and any(a["aim_id"] == t["aim_id"] and a["epistemic_state"] == "E6" for a in aims)
        ],
        unmet_gates=unmet_gates,
        design_details=design_details,
    )
    if key_findings and key_findings[0].get("estimate_census"):
        note = _de_family_note(key_findings[0]["estimate_census"])
        executive_summary["lead"] = f"{note} {executive_summary['lead']}"
    if INVALID_FAMILY in unmet_gates and not key_findings:
        executive_summary["lead"] = "DE results withheld because family verification failed."
        executive_summary["seal_summary"] = None
        executive_summary["scope_note"] = INVALID_FAMILY
    if no_estimates:
        executive_summary["lead"] = "No DE estimates are available. See the retained failure rows."
        executive_summary["seal_summary"] = None
        executive_summary["scope_note"] = NO_ESTIMATE
    if withdrawn:
        note = "The report excludes withdrawn compute evidence."
        executive_summary["lead"] = f"{note} {executive_summary['lead']}" if key_findings else note
    approvals = [
        {
            "approval_id": str(r["approval_id"]),
            "plan_id": str(r["plan_id"]),
            "signer_id": str(r["signer_id"]),
            "signer_role": str(r["role"]),
            "key_id": str(r["key_id"]),
            "created_at": str(r["verified_at"]),
        }
        for r in approval_rows
    ]

    report_raw: dict[str, Any] = {
        "ok": True,
        "read_only": read_only,
        "workspace_mode": policy.workspace_mode,
        "workspace_id": policy.workspace_id,
        "session": {
            "session_id": str(srow["session_id"]),
            "title": str(srow["title"]),
            "workspace_mode": str(srow["workspace_mode"]),
            "revision": int(srow["revision"]),
            "created_at": str(srow["created_at"]),
            "updated_at": str(srow["updated_at"]),
        },
        "headline": headline,
        "subtitle_datasets": subtitle_datasets,
        "executive_summary": executive_summary,
        "key_findings": key_findings,
        "verification_checks": verification_checks,
        "branches": branches,
        "workflow_graph": workflow_graph,
        "forking_paths_audit": forking_paths_audit,
        "kpis": {
            "outcome": outcome,
            "evidence_tier": best_tier,
            "evidence_label": ev_label,
            "evidence_tier_label": tier_readable,
            "evidence_provisional": provisional,
            "datasets": len(datasets),
            "completed_analyses": len(primary_runs),
            "failed_runs": len(execution_diagnostics),
            "figures": len(figures),
            "verified_citations": len(citations),
            "branches": len(branches),
            "backtracks": len(workflow_graph["backtracks"]),
        },
        "data_and_design": {
            "datasets": datasets,
            "design_and_estimand": design_summary,
            "design_details": design_details,
            "artifact_inventory": inventory,
        },
        "questions": aims,
        "methods": methods,
        "findings_and_figures": {
            "runs": runs,
            "primary_runs": primary_runs,
            "execution_diagnostics": execution_diagnostics,
            "de_family_holds": family_holds,
            "figures": figures,
            "tables": tables,
            "table_previews": table_previews,
        },
        "conclusions_and_uncertainty": {
            "highest_evidence_tier": best_tier,
            "evidence_label": ev_label,
            "evidence_tier_label": tier_readable,
            "evidence_provisional": provisional,
            "conclusions_summary": executive_summary["seal_summary"]
            or executive_summary["scope_note"]
            or (unmet_gates[0] if unmet_gates else None),
            "competing_explanations": competing_explanations,
            "evidence_ladder": _build_evidence_ladder(best_tier),
            "stopping": stopping,
            "abstained_aims": abstained_aims,
            "reviews": reviews,
            "unmet_gates": unmet_gates,
            "clinical_release_allowed": False,
        },
        "references": {
            "citations": citations,
            "custody": {
                "ledger_verified": ok_chain,
                "ledger_events": n_events,
                "ledger_head_sha256": head_sha,
                "dag_verified": ok_dag,
                "dag_nodes": n_nodes,
                "approvals": approvals,
            },
        },
        "clinical_release_allowed": False,
    }
    report_raw["retirement_policy"] = POLICY
    require_current(report_raw)
    scrubbed = scrub_fn(report_raw)
    if isinstance(scrubbed, dict):
        scrubbed["clinical_release_allowed"] = False
        conclusions = scrubbed.get("conclusions_and_uncertainty")
        if isinstance(conclusions, dict):
            conclusions["clinical_release_allowed"] = False
    return dict(scrubbed) if isinstance(scrubbed, dict) else report_raw


# ---------------------------------------------------------------------------
# Interactive Plotly Spec Synthesis & Sandboxed Offline Iframe Rendering
# ---------------------------------------------------------------------------


def _theme_palette(theme: str) -> dict[str, str]:
    if theme == "dark":
        return {
            "paper_bg": "#0f172a",
            "plot_bg": "#111827",
            "ink": "#e2e8f0",
            "muted": "#94a3b8",
            "grid": "rgba(148, 163, 184, 0.18)",
            "zero": "rgba(148, 163, 184, 0.45)",
            "hover_bg": "#1e293b",
            "hover_border": "#475569",
        }
    return {
        "paper_bg": "#ffffff",
        "plot_bg": "#f8fafc",
        "ink": "#0f172a",
        "muted": "#475569",
        "grid": "rgba(15, 23, 42, 0.08)",
        "zero": "rgba(15, 23, 42, 0.35)",
        "hover_bg": "#ffffff",
        "hover_border": "#cbd5e1",
    }


def _polish_plotly_figure(figure: dict[str, Any]) -> dict[str, Any]:
    """Ensure crisp heatmap cells and non-overlapping top-placed horizontal legends."""
    traces = figure.get("data")
    if not isinstance(traces, list):
        return figure
    polished_traces: list[Any] = []
    has_non_heatmap = False
    for tr in traces:
        if isinstance(tr, dict) and tr.get("type") == "heatmap":
            item = dict(tr)
            item["zsmooth"] = False
            item.setdefault("xgap", 1)
            item.setdefault("ygap", 1)
            polished_traces.append(item)
        else:
            if isinstance(tr, dict):
                has_non_heatmap = True
            polished_traces.append(tr)

    raw_layout = figure.get("layout")
    layout: dict[str, Any] = dict(raw_layout) if isinstance(raw_layout, dict) else {}
    raw_legend = layout.get("legend")
    legend: dict[str, Any] = dict(raw_legend) if isinstance(raw_legend, dict) else {}
    show_legend = layout.get("showlegend") is not False and (
        len(polished_traces) > 1 or bool(legend)
    )
    if has_non_heatmap and show_legend and legend.get("orientation", "h") == "h":
        legend["orientation"] = "h"
        legend["x"] = 0.5
        legend["xanchor"] = "center"
        legend["y"] = 1.02
        legend["yanchor"] = "bottom"
        layout["legend"] = legend
        raw_margin = layout.get("margin")
        margin: dict[str, Any] = dict(raw_margin) if isinstance(raw_margin, dict) else {}
        margin["t"] = max(int(margin.get("t", 78)), 118)
        layout["margin"] = margin
        raw_title = layout.get("title")
        if isinstance(raw_title, str):
            layout["title"] = {
                "text": raw_title,
                "x": 0.0,
                "xanchor": "left",
                "yref": "container",
                "y": 0.97,
                "yanchor": "top",
            }
        elif isinstance(raw_title, dict):
            title_d = dict(raw_title)
            title_d["yref"] = "container"
            title_d["y"] = 0.97
            title_d["yanchor"] = "top"
            layout["title"] = title_d
        raw_annots = layout.get("annotations")
        if isinstance(raw_annots, list):
            updated_annots: list[Any] = []
            for ann in raw_annots:
                if (
                    isinstance(ann, dict)
                    and ann.get("yref") == "paper"
                    and isinstance(ann.get("y"), (int, float))
                    and 1.0 <= float(ann["y"]) < 1.17
                ):
                    ann_copy = dict(ann)
                    ann_copy["y"] = 1.17
                    ann_copy["yanchor"] = "bottom"
                    updated_annots.append(ann_copy)
                else:
                    updated_annots.append(ann)
            layout["annotations"] = updated_annots

    return validate_plotly_figure({**figure, "data": polished_traces, "layout": layout})


def _apply_theme_to_plotly_figure(
    fig: Mapping[str, Any],
    *,
    theme: str,
    title: str | None = None,
    epistemic_subtitle: str = "",
) -> dict[str, Any]:
    pal = _theme_palette(theme)
    data = list(fig.get("data") or [])
    layout = dict(fig.get("layout") or {})
    layout["paper_bgcolor"] = pal["paper_bg"]
    layout["plot_bgcolor"] = pal["plot_bg"]
    existing_font = layout.get("font")
    font_base: dict[str, Any] = dict(existing_font) if isinstance(existing_font, dict) else {}
    layout["font"] = {
        **font_base,
        "family": "Inter, system-ui, -apple-system, sans-serif",
        "size": 12,
        "color": pal["ink"],
    }
    layout["hoverlabel"] = {
        "bgcolor": pal["hover_bg"],
        "bordercolor": pal["hover_border"],
        "font": {"color": pal["ink"], "size": 12},
    }
    layout.setdefault("autosize", True)
    layout.setdefault("margin", {"l": 64, "r": 28, "t": 68, "b": 56})
    if title and not layout.get("title"):
        layout["title"] = {
            "text": html.escape(title),
            "x": 0.01,
            "xanchor": "left",
            "font": {"size": 14, "color": pal["ink"]},
        }
    for axis_key in ("xaxis", "yaxis"):
        ax = dict(layout.get(axis_key) or {})
        ax.setdefault("gridcolor", pal["grid"])
        ax.setdefault("zerolinecolor", pal["zero"])
        ax.setdefault("automargin", True)
        layout[axis_key] = ax
    if epistemic_subtitle:
        annots = list(layout.get("annotations") or [])
        if not any(
            isinstance(a, dict) and "clinical_release_allowed" in str(a.get("text") or "")
            for a in annots
        ):
            annots.append(
                {
                    "text": html.escape(epistemic_subtitle),
                    "xref": "paper",
                    "yref": "paper",
                    "x": 0.01,
                    "y": 1.07,
                    "xanchor": "left",
                    "yanchor": "bottom",
                    "showarrow": False,
                    "font": {"size": 10.5, "color": pal["muted"]},
                }
            )
            layout["annotations"] = annots
    config = dict(TRIMMED_PLOTLY_CONFIG)
    return validate_plotly_figure(
        sanitize_finite_value({"data": data, "layout": layout, "config": config})
    )


def build_plotly_spec_for_artifact(
    *,
    ops: WorkspaceKernelService,
    ledger: CustodyLedger,
    session_id: str,
    artifact_id: str,
    theme: str = "light",
) -> dict[str, Any]:
    """Build or load a validated interactive Plotly JSON spec + sidecar table for an artifact."""
    resolved, expected_sha = ops.resolve_artifact(artifact_id, session_id=session_id)
    census = ops.verify_display_families(session_id, artifact_id)
    with ledger.transaction() as conn:
        arow = conn.execute(
            "SELECT artifact_id, relative_path, format, measurement_class, metadata_json "
            "FROM artifacts WHERE session_id = ? AND artifact_id = ?",
            (session_id, artifact_id),
        ).fetchone()
        if arow is None:
            raise KeyError(f"Unknown artifact: {artifact_id}")
        fmt_low = str(arow["format"]).lower()
        meta = _parse_json_obj(arow["metadata_json"])
        sidecar = read_provenance_sidecar(resolved)
        plotly_doc = _read_companion_plotly_json(resolved)
        if fmt_low == "plotly_json" and not plotly_doc:
            plotly_doc = _read_bounded_json_file(resolved, limit=4 * 1024 * 1024)

        src_aid: str | None = None
        src_name: str | None = None
        src_path: Path | None = None
        if fmt_low in _TABULAR_FORMATS:
            src_aid = artifact_id
            src_name = Path(str(arow["relative_path"])).name
            src_path = resolved
        else:
            meta_src_id = str(
                meta.get("source_artifact_id") or sidecar.get("source_artifact_id") or ""
            )
            data_sha = str(sidecar.get("data_artifact_sha256") or "")
            srow = None
            if meta_src_id:
                srow = conn.execute(
                    "SELECT artifact_id, relative_path FROM artifacts "
                    "WHERE session_id = ? AND artifact_id = ?",
                    (session_id, meta_src_id),
                ).fetchone()
            elif data_sha:
                srow = conn.execute(
                    "SELECT artifact_id, relative_path FROM artifacts "
                    "WHERE session_id = ? AND sha256 = ? AND format IN "
                    "('csv', 'tsv', 'parquet', 'pq', 'arrow', 'ipc') LIMIT 1",
                    (session_id, data_sha),
                ).fetchone()
            if srow is not None:
                src_aid = str(srow["artifact_id"])
                src_name = Path(str(srow["relative_path"])).name

    if src_path is None and src_aid is not None:
        src_path, _ = ops.resolve_artifact(src_aid, session_id=session_id)
        census = ops.verify_display_families(session_id, src_aid)

    require_current(sidecar, meta, plotly_doc)
    hdr = sidecar.get("epistemic_header")
    hdr_obj = hdr if isinstance(hdr, dict) else {}
    ev_level = str(hdr_obj.get("evidence_level") or meta.get("evidence_level") or "L1")
    ep_status = str(
        hdr_obj.get("epistemic_status") or meta.get("epistemic_status") or "exploratory"
    )
    ep_subtitle = f"{ev_level} · {ep_status} · clinical_release_allowed=false"
    fallback_name = Path(str(arow["relative_path"])).name
    title = _figure_title_from_sources(
        sidecar=sidecar,
        meta=meta,
        plotly_doc=plotly_doc,
        source_table_name=src_name,
        fallback_name=fallback_name,
        plot_id=str(sidecar.get("plot_id") or artifact_id),
    )
    caption = str(sidecar.get("caption") or meta.get("caption") or "").strip() or None

    verified_header = None
    if census is not None:
        if src_aid != artifact_id:
            _require_de_header(sidecar, census)
        verified_header = EpistemicPlotHeader.model_validate(
            {
                **hdr_obj,
                "evidence_level": ev_level,
                "epistemic_status": ep_status,
                "biological_unit_count": hdr_obj.get("biological_unit_count", 0),
                "observation_count": census["rows"],
                "tested_universe_size": census["estimated"] + census["failed"],
                "n_failed": census["failed"],
            }
        )
        hdr_obj = verified_header.model_dump(mode="json")
        caption = f"{caption or ''} {_de_family_note(census)}".strip()

    sidecar_table: dict[str, Any] | None = None
    df_src: pd.DataFrame | None = None
    if src_path is not None and src_aid is not None and src_name is not None:
        df_src = read_tabular_file(src_path)
        if is_de_result_columns(df_src.columns) and not estimate_mask(df_src).any():
            raise PermissionError(NO_ESTIMATE)
        sidecar_table = _table_preview_from_df(
            df=df_src,
            aid=src_aid,
            name=src_name,
            session_id=session_id,
            role="summary",
            max_rows=_MAX_SIDECAR_PREVIEW_ROWS,
            max_cols=_MAX_PREVIEW_COLS,
        )

    chart_type = str(sidecar.get("chart_type") or meta.get("chart_type") or fmt_low)
    if plotly_doc and isinstance(plotly_doc.get("data"), list):
        figure = _apply_theme_to_plotly_figure(
            plotly_doc, theme=theme, title=title, epistemic_subtitle=ep_subtitle
        )
        chart_type = _infer_rendered_chart_type(figure, chart_type)
    elif df_src is not None and not df_src.empty:
        df_nat = sort_dataframe_naturally(df_src)
        chart_hint = chart_type if chart_type not in _TABULAR_FORMATS else None
        figure = synthesize_plotly_from_table(
            df_nat,
            title=title,
            caption=caption or "",
            chart_hint=chart_hint,
            epistemic_header=verified_header,
            epistemic_subtitle="" if verified_header else ep_subtitle,
            theme=theme,
        )
        chart_type = (
            "volcano"
            if is_de_result_columns(df_nat.columns)
            else _infer_rendered_chart_type(figure, chart_type)
        )
    else:
        raise ValueError(
            f"No interactive Plotly spec or tabular source for artifact {artifact_id!r}"
        )
    figure = _polish_plotly_figure(figure)

    sid_q = quote(session_id, safe="")
    csv_url = (
        f"/api/sessions/{sid_q}/table/{quote(src_aid, safe='')}?format=csv" if src_aid else None
    )
    _ = expected_sha
    return {
        "ok": True,
        "artifact_id": artifact_id,
        "title": title,
        "caption": caption,
        "chart_type": chart_type,
        "source_artifact_id": src_aid,
        "source_table_name": src_name,
        "estimate_census": census,
        "epistemic_header": hdr_obj
        or {
            "evidence_level": ev_level,
            "epistemic_status": ep_status,
            "clinical_release_allowed": False,
        },
        "figure": figure,
        "sidecar_table": sidecar_table,
        "csv_url": csv_url,
        "clinical_release_allowed": False,
    }


def render_plotly_iframe_html(
    figure: Mapping[str, Any],
    *,
    theme: str,
    nonce: str,
    title: str,
    plotly_script_src: str = "/api/studio/vendor/plotly.js",
) -> str:
    """Render a sandboxed CSP-nonce offline Plotly iframe HTML page."""
    pal = _theme_palette(theme)
    safe_json = (
        json.dumps(sanitize_finite_value(dict(figure)), ensure_ascii=True, allow_nan=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    safe_title = html.escape(title)
    safe_src = html.escape(plotly_script_src, quote=True)
    return (
        "<!doctype html>\n"
        f'<html lang="en" data-theme="{html.escape(theme, quote=True)}"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{safe_title}</title>"
        "<style>"
        "*{box-sizing:border-box}"
        f"html,body{{margin:0;padding:0;width:100%;height:100%;background:{pal['paper_bg']};"
        f"color:{pal['ink']};font:13px/1.4 Inter,system-ui,-apple-system,sans-serif;overflow:auto}}"
        "#plot{width:100%;height:100%;min-height:300px}"
        f"#plot-status{{padding:10px 14px;color:{pal['muted']};font-size:12px}}"
        "</style></head><body>"
        f'<div id="plot" role="img" aria-label="{safe_title}"></div>'
        '<div id="plot-status" role="status">Rendering interactive chart…</div>'
        f'<script id="figure-data" type="application/json" nonce="{nonce}">{safe_json}</script>'
        f'<script nonce="{nonce}" src="{safe_src}"></script>'
        f'<script nonce="{nonce}">'
        "(function(){"
        "var st=document.getElementById('plot-status');"
        "var el=document.getElementById('plot');"
        "try{"
        "var fig=JSON.parse(document.getElementById('figure-data').textContent||'{}');"
        "var cfg=Object.assign({responsive:true,displaylogo:false,showSendToCloud:false,"
        "modeBarButtonsToRemove:['toImage','sendDataToCloud','lasso2d','select2d']},fig.config||{});"
        "if(typeof Plotly==='undefined'){throw new Error('Offline Plotly bundle unavailable');}"
        "Plotly.newPlot(el,fig.data||[],fig.layout||{},cfg).then(function(){"
        "if(st){st.remove();}"
        "if(typeof ResizeObserver!=='undefined'){"
        "new ResizeObserver(function(){Plotly.Plots.resize(el);}).observe(el);"
        "}"
        "});"
        "}catch(err){if(st){st.textContent='Chart render error: '+"
        "(err&&err.message?err.message:String(err));}}"
        "})();"
        "</script></body></html>"
    )


# ---------------------------------------------------------------------------
# Deterministic Research Package ZIP Export (JSON + MD + Offline Interactive HTML)
# ---------------------------------------------------------------------------


def _write_zip_entry(
    zf: zipfile.ZipFile,
    arcname: str,
    data: bytes,
    sha256sums: dict[str, str],
) -> None:
    info = zipfile.ZipInfo(filename=arcname, date_time=_FIXED_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(info, data)
    sha256sums[arcname] = sha256_bytes(data)


def _safe_zip_component(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", Path(raw).name).lstrip(".")
    return cleaned[:96] or "artifact"


def _render_summary_markdown(report: Mapping[str, Any]) -> str:
    sess = report.get("session") or {}
    kpis = report.get("kpis") or {}
    exec_sum = report.get("executive_summary") or {}
    tier_txt = kpis.get("evidence_tier_label") or kpis.get("evidence_label", "Pending")
    lines = [
        f"# {report.get('headline') or sess.get('title') or 'Research Report'}",
        "",
        f"- **Session**: `{sess.get('session_id', '')}`",
        f"- **Outcome**: {kpis.get('outcome', 'Pending')}",
        f"- **Evidence tier**: {tier_txt}",
        "- **Clinical release**: `clinical_release_allowed = false`",
        "",
    ]
    if exec_sum.get("lead"):
        lines.extend(["## Executive Summary", "", str(exec_sum["lead"]), ""])
    findings = report.get("key_findings") or []
    if findings:
        lines.extend(
            [
                "## Key Findings",
                "",
                "| Finding | Observed | Interpretation |",
                "| --- | --- | --- |",
            ]
        )
        for f in findings:
            lines.append(
                f"| {f.get('label', '')} | {f.get('headline_value', '')} | {f.get('detail', '')} |"
            )
        lines.append("")
    datasets = (report.get("data_and_design") or {}).get("datasets") or []
    if datasets:
        lines.extend(
            [
                "## Datasets",
                "",
                "| Dataset | Format | Obs | Features | Representation |",
                "| --- | --- | ---: | ---: | --- |",
            ]
        )
        for ds in datasets:
            lines.append(
                f"| {ds.get('name', '')} | {ds.get('format', '')} | {ds.get('n_obs', '—')} | "
                f"{ds.get('n_vars', '—')} | {ds.get('representation', '')} |"
            )
        lines.append("")
    checks = report.get("verification_checks") or []
    if checks:
        lines.extend(
            [
                "## Verification Checks",
                "",
                "| Check | Outcome | Detail |",
                "| --- | --- | --- |",
            ]
        )
        for ch in checks:
            lines.append(
                f"| {ch.get('check', '')} | {ch.get('outcome', '')} | {ch.get('detail', '')} |"
            )
        lines.append("")
    concl = report.get("conclusions_and_uncertainty") or {}
    if concl.get("conclusions_summary"):
        lines.extend(["## Conclusions & Uncertainty", "", str(concl["conclusions_summary"]), ""])
    unmet = concl.get("unmet_gates") or []
    if unmet:
        lines.append("### Unmet Gates & Limitations")
        for g in unmet:
            lines.append(f"- {g}")
        lines.append("")
    cits = (report.get("references") or {}).get("citations") or []
    if cits:
        lines.append("## References")
        for c in cits:
            parts = [p for p in (c.get("authors"), c.get("year"), c.get("journal")) if p]
            meta_txt = f" ({', '.join(parts)})" if parts else ""
            url = c.get("url") or c.get("identifier") or ""
            lines.append(f"- {c.get('title', '')}{meta_txt} — {url}")
        lines.append("")
    return "\n".join(lines)


def _render_methods_markdown(report: Mapping[str, Any]) -> str:
    lines = ["# Methods, Design, and Custody", ""]
    dd = report.get("data_and_design") or {}
    if dd.get("design_and_estimand"):
        lines.extend(["## Design & Estimand", "", str(dd["design_and_estimand"]), ""])
    aims = report.get("questions") or []
    if aims:
        lines.append("## Research Aims")
        for a in aims:
            lines.append(
                f"- **`{a.get('aim_id')}`** ({a.get('epistemic_state')} / {a.get('claim_tier')}): "
                f"{a.get('question')}"
            )
        lines.append("")
    methods = report.get("methods") or []
    if methods:
        lines.append("## Chronological Analysis Steps")
        for m in methods:
            status_tag = " [failed attempt]" if m.get("is_failed_attempt") else ""
            lines.append(
                f"- **Step {m.get('step_index')}: {m.get('step_name')}**{status_tag} — "
                f"`{m.get('kernel_id')}` (`{m.get('execution_lane')}`, "
                f"`plan_sha256={str(m.get('plan_sha256') or '')[:16]}`)"
            )
        lines.append("")
    fp_audit = report.get("forking_paths_audit")
    if isinstance(fp_audit, Mapping) and fp_audit:
        lines.extend(
            [
                "## Forking-Paths Audit",
                (
                    f"- Total runs: `{fp_audit.get('total_runs', 0)}` "
                    f"(completed: `{fp_audit.get('completed_runs', 0)}`, "
                    f"outcome-revealing: `{fp_audit.get('outcome_revealing_runs', 0)}`)"
                ),
                f"- Any L1 cap active: `{bool(fp_audit.get('any_l1_cap_active', False))}`",
            ]
        )
        flagged = fp_audit.get("flagged_confirmatory_run_ids") or []
        if flagged:
            lines.append(f"- L1-capped confirmatory runs: `{', '.join(str(x) for x in flagged)}`")
        if fp_audit.get("disclosure"):
            lines.append(f"- Disclosure: {fp_audit['disclosure']}")
        lines.append("")
    custody = (report.get("references") or {}).get("custody") or {}
    head_sha = custody.get("ledger_head_sha256", "")
    lines.extend(
        [
            "## Custody Verification",
            (
                f"- Ledger verified: `{custody.get('ledger_verified')}` "
                f"({custody.get('ledger_events')} events, head `{head_sha}`)"
            ),
            (
                f"- ExecutionDAG verified: `{custody.get('dag_verified')}` "
                f"({custody.get('dag_nodes')} nodes)"
            ),
            "- `clinical_release_allowed = false`",
            "",
        ]
    )
    return "\n".join(lines)


def _render_standalone_report_html(
    report: Mapping[str, Any],
    *,
    plotly_specs: dict[str, dict[str, Any]],
) -> str:
    sess = report.get("session") or {}
    kpis = report.get("kpis") or {}
    exec_sum = report.get("executive_summary") or {}
    headline = html.escape(str(report.get("headline") or sess.get("title") or "Research Report"))
    lead = html.escape(str(exec_sum.get("lead") or ""))
    tier_lbl = html.escape(
        str(kpis.get("evidence_tier_label") or kpis.get("evidence_label") or "Pending")
    )

    finding_cards: list[str] = []
    for f in (report.get("key_findings") or [])[:6]:
        finding_cards.append(
            "<div class='card'>"
            f"<div class='label'>{html.escape(str(f.get('label') or ''))}</div>"
            f"<div class='val'>{html.escape(str(f.get('headline_value') or ''))}</div>"
            f"<div class='det'>{html.escape(str(f.get('detail') or ''))}</div>"
            "</div>"
        )

    fig_blocks: list[str] = []
    fig_data_map: dict[str, Any] = {}
    for idx, fig in enumerate((report.get("findings_and_figures") or {}).get("figures") or []):
        aid = str(fig.get("artifact_id") or f"fig_{idx}")
        ftitle = html.escape(str(fig.get("title") or aid))
        fcaption = html.escape(str(fig.get("caption") or ""))
        if aid in plotly_specs:
            div_id = f"plotly-fig-{idx}"
            fig_data_map[div_id] = plotly_specs[aid]["figure"]
            fig_blocks.append(
                f"<figure><h3>{ftitle}</h3><div id='{div_id}' class='plot'></div>"
                f"<figcaption>{fcaption}</figcaption></figure>"
            )
        else:
            fig_blocks.append(
                f"<figure><h3>{ftitle}</h3><figcaption>{fcaption}</figcaption></figure>"
            )

    plotly_script = ""
    if fig_data_map:
        try:
            _, plain_js = load_vendored_plotly_bytes()
            safe_map = (
                json.dumps(sanitize_finite_value(fig_data_map), ensure_ascii=True, allow_nan=False)
                .replace("<", "\\u003c")
                .replace(">", "\\u003e")
            )
            plotly_script = (
                f"<script>{plain_js.decode('utf-8')}</script>"
                f"<script id='dh-figures' type='application/json'>{safe_map}</script>"
                "<script>(function(){var m=JSON.parse("
                "document.getElementById('dh-figures').textContent||'{}');"
                "Object.keys(m).forEach(function(id){var el=document.getElementById(id);"
                "if(el&&window.Plotly){Plotly.newPlot(el,m[id].data||[],m[id].layout||{},"
                "m[id].config||{responsive:true,displaylogo:false});}});})();</script>"
            )
        except Exception:
            plotly_script = ""

    css = (
        "body{font-family:Inter,system-ui,sans-serif;max-width:1080px;margin:2rem auto;"
        "padding:0 1.25rem;color:#0f172a;background:#fff;line-height:1.55}"
        "header{border-bottom:1px solid #e2e8f0;padding-bottom:1rem}"
        ".meta{font-size:.82rem;color:#475569;text-transform:uppercase;letter-spacing:.04em}"
        ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));"
        "gap:1rem;margin:1.25rem 0}"
        ".card{border:1px solid #e2e8f0;border-radius:10px;padding:1rem;background:#f8fafc}"
        ".label{font-size:.78rem;color:#475569;font-weight:600}"
        ".val{font-size:1.05rem;font-weight:700;margin:.25rem 0}"
        ".det{font-size:.84rem;color:#334155}"
        "figure{margin:1.5rem 0;border:1px solid #e2e8f0;border-radius:10px;padding:1rem}"
        ".plot{width:100%;height:420px}"
        "figcaption{font-size:.84rem;color:#475569;margin-top:.5rem}"
    )
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{headline}</title><style>{css}</style></head><body><header>"
        f"<div class='meta'>DevHarness Companion Studio · {tier_lbl} · "
        "clinical_release_allowed=false</div>"
        f"<h1>{headline}</h1><p>{lead}</p></header>"
        f"<section><h2>Key Findings</h2><div class='grid'>{''.join(finding_cards)}</div></section>"
        f"<section><h2>Interactive Figures</h2>{''.join(fig_blocks)}</section>"
        f"{plotly_script}</body></html>"
    )


def _bundle_figure_plotly_entry(
    zf: zipfile.ZipFile,
    *,
    ops: WorkspaceKernelService,
    ledger: CustodyLedger,
    session_id: str,
    aid: str,
    scrub_fn: Callable[[Any], Any] | None,
    plotly_specs: dict[str, dict[str, Any]],
    sha256sums: dict[str, str],
) -> None:
    try:
        pspec = build_plotly_spec_for_artifact(
            ops=ops,
            ledger=ledger,
            session_id=session_id,
            artifact_id=aid,
            theme="light",
        )
        if scrub_fn is not None:
            scrubbed_fig = scrub_fn(pspec["figure"])
            if isinstance(scrubbed_fig, dict):
                pspec["figure"] = scrubbed_fig
            scrubbed_title = scrub_fn(pspec.get("title", ""))
            if scrubbed_title is not None:
                pspec["title"] = str(scrubbed_title)
        plotly_specs[aid] = pspec
        _write_zip_entry(
            zf,
            f"figures/{aid}.plotly.json",
            canonical_json_bytes(pspec["figure"]),
            sha256sums,
        )
    except PermissionError:
        raise
    except Exception:
        pass


def build_session_package_zip(
    *,
    report: dict[str, Any],
    ops: WorkspaceKernelService,
    session_id: str,
    ledger: CustodyLedger | None = None,
    scrub_fn: Callable[[Any], Any] | None = None,
    max_file_bytes: int = 25 * 1024 * 1024,
    max_total_bytes: int = 100 * 1024 * 1024,
) -> tuple[bytes, str]:
    """Build a custody-verified research package ZIP with SHA256SUMS.json and interactive HTML."""
    require_current(report)
    if (
        report.get("retirement_policy") != POLICY
        or report.get("session", {}).get("session_id") != session_id
    ):
        raise PermissionError("Package requires a current session report")
    # A caller may keep an old report or alter its findings after review. Rebuild
    # from the same verified workspace before writing any package bytes.
    fresh = build_session_report(
        policy=load_workspace_policy(ops.workspace),
        ledger=ops.ledger,
        dag=ops.dag,
        ops=ops,
        session_id=session_id,
        read_only=bool(report["read_only"]),
        scrub_fn=scrub_fn or (lambda value: value),
    )
    if canonical_json_bytes(fresh) != canonical_json_bytes(report):
        raise PermissionError("Stale or altered session report")
    buf = io.BytesIO()
    sha256sums: dict[str, str] = {}
    bundled_files: list[dict[str, Any]] = []
    referenced_inputs: list[dict[str, Any]] = []
    bundled_bytes = 0
    plotly_specs: dict[str, dict[str, Any]] = {}

    data_and_design = report.get("data_and_design")
    inventory = (
        data_and_design.get("artifact_inventory", []) if isinstance(data_and_design, dict) else []
    )
    references = report.get("references")
    custody = references.get("custody", {}) if isinstance(references, dict) else {}

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_zip_entry(zf, "report.json", canonical_json_bytes(report), sha256sums)
        _write_zip_entry(
            zf,
            "summary.md",
            _render_summary_markdown(report).encode("utf-8"),
            sha256sums,
        )
        _write_zip_entry(
            zf,
            "methods.md",
            _render_methods_markdown(report).encode("utf-8"),
            sha256sums,
        )
        _write_zip_entry(
            zf,
            "custody_verification.json",
            canonical_json_bytes({"custody": custody, "clinical_release_allowed": False}),
            sha256sums,
        )

        for item in inventory:
            if not isinstance(item, dict):
                continue
            aid = str(item.get("artifact_id") or "")
            if not aid:
                continue
            path, expected_sha = ops.resolve_artifact(aid, session_id=session_id)
            require_current(read_provenance_sidecar(path))
            verify_saved_figure(ops, session_id, aid, path)
            file_size = int(path.stat().st_size)
            source_lane = str(item.get("source_lane") or "")
            meas_class = str(item.get("measurement_class") or "")
            fmt = str(item.get("format") or "").lower()
            safe_name = _safe_zip_component(str(item.get("name") or path.name))

            if source_lane == "intake":
                referenced_inputs.append(
                    {
                        "artifact_id": aid,
                        "name": safe_name,
                        "sha256": expected_sha,
                        "size_bytes": file_size,
                        "reason": "intake_reference_only",
                    }
                )
                continue
            if file_size > max_file_bytes or bundled_bytes + file_size > max_total_bytes:
                referenced_inputs.append(
                    {
                        "artifact_id": aid,
                        "name": safe_name,
                        "sha256": expected_sha,
                        "size_bytes": file_size,
                        "reason": "exceeds_package_size_cap",
                    }
                )
                continue

            is_fig = meas_class == "plot_spec" or fmt in _FIGURE_FORMATS
            if is_fig:
                folder = "figures"
                member_base = safe_name if safe_name.startswith(f"{aid}.") else f"{aid}_{safe_name}"
            elif fmt in _CODE_FORMATS:
                folder = "code"
                member_base = f"{aid}_{safe_name}"
            elif fmt == "json":
                folder = "metadata"
                member_base = f"{aid}_{safe_name}"
            else:
                folder = "tables"
                member_base = f"{aid}_{safe_name}"
            arcname = f"{folder}/{member_base}"
            file_bytes = path.read_bytes()
            if sha256_bytes(file_bytes) != expected_sha:
                raise PermissionError("Artifact SHA-256 changed during export")
            bundled_bytes += len(file_bytes)
            _write_zip_entry(zf, arcname, file_bytes, sha256sums)
            bundled_files.append(
                {
                    "artifact_id": aid,
                    "path": arcname,
                    "sha256": expected_sha,
                    "size_bytes": len(file_bytes),
                }
            )

            sidecar = Path(f"{path}.provenance.json")
            if sidecar.exists() and not sidecar.is_symlink() and sidecar.is_file():
                if int(sidecar.stat().st_size) <= _MAX_PROVENANCE_SIDECAR_BYTES:
                    sidecar_bytes = sidecar.read_bytes()
                    _write_zip_entry(zf, f"{arcname}.provenance.json", sidecar_bytes, sha256sums)

            if is_fig and ledger is not None:
                _bundle_figure_plotly_entry(
                    zf,
                    ops=ops,
                    ledger=ledger,
                    session_id=session_id,
                    aid=aid,
                    scrub_fn=scrub_fn,
                    plotly_specs=plotly_specs,
                    sha256sums=sha256sums,
                )

        html_doc = _render_standalone_report_html(report, plotly_specs=plotly_specs)
        _write_zip_entry(zf, "report.html", html_doc.encode("utf-8"), sha256sums)

        manifest = {
            "schema_version": "devharness.package/2",
            "session_id": session_id,
            "bundled_files": bundled_files,
            "referenced_inputs": referenced_inputs,
            "clinical_release_allowed": False,
        }
        _write_zip_entry(zf, "MANIFEST.json", canonical_json_bytes(manifest), sha256sums)
        info = zipfile.ZipInfo(filename="SHA256SUMS.json", date_time=_FIXED_ZIP_TIME)
        info.compress_type = zipfile.ZIP_DEFLATED
        zf.writestr(
            info,
            canonical_json_bytes({"files": sha256sums, "clinical_release_allowed": False}),
        )

    return buf.getvalue(), f"{_safe_zip_component(session_id)}-research-package.zip"
