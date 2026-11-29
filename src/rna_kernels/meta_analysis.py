"""Inverse-variance synthesis of cohort-level signed effects on a common scale."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from scipy.optimize import minimize_scalar
from scipy.stats import chi2, norm, t

from devbench.core._files import read_bounded_file
from devbench.core._hashing import decode_receipt_json
from rna_kernels.network_inputs import bh_adjust


def _label(value, field):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"invalid {field}")
    return value


def _fields(record, allowed):
    if not isinstance(record, dict) or set(record) - set(allowed):
        raise ValueError("unexpected field: only inverse-variance effect synthesis")


def _direction(record):
    pair = tuple(_label(record.get(k), k) for k in ("numerator", "denominator"))
    if pair[0] == pair[1]:
        raise ValueError("contrast needs distinct numerator and denominator")
    return pair


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("effect and standard error must be finite numbers")
    return float(value)


SIGNED_EFFECT_SCALES = {
    "log2_fold_change",
    "ln_fold_change",
    "log_odds_ratio",
    "log_risk_ratio",
    "log_hazard_ratio",
    "mean_difference",
    "standardized_mean_difference",
    "risk_difference",
    "hedges_g",
    "cohens_d",
}


def _effect_basis(record):
    if not isinstance(record, dict):
        raise ValueError("each study must declare a signed additive effect scale")
    scale = record.get("effect_scale")
    if not isinstance(scale, str) or scale not in SIGNED_EFFECT_SCALES:
        raise ValueError("explicit, recognized signed additive effect scale required")
    unit = record.get("effect_unit")
    if unit is not None or scale == "mean_difference":
        _label(unit, "effect_unit")
    return scale, unit


def _study(record, contrast):
    _fields(
        record,
        (
            "study_id",
            "numerator",
            "denominator",
            "gene_universe",
            "effects",
            "effect_scale",
            "effect_unit",
        ),
    )
    name = _label(record.get("study_id"), "study_id")
    direction = _direction(record)
    if direction not in (contrast, contrast[::-1]):
        raise ValueError("incompatible contrast identity")
    polarity = 1 if direction == contrast else -1
    genes = record.get("gene_universe")
    if not isinstance(genes, list) or not genes:
        raise ValueError("explicit gene_universe required in each study")
    universe = {_label(g, "gene_id") for g in genes}
    if len(genes) != len(universe):
        raise ValueError("duplicate gene_id in gene_universe")
    effects = {}
    if not isinstance(record.get("effects"), list):
        raise ValueError("each study needs signed effects and standard errors")
    for row in record["effects"]:
        _fields(row, ("gene_id", "effect", "se"))
        gene = _label(row.get("gene_id"), "gene_id")
        if gene not in universe or gene in effects:
            raise ValueError("unexpected or duplicate effect gene_id")
        effect, se = _number(row.get("effect")), _number(row.get("se"))
        if se <= 0:
            raise ValueError("standard errors must be positive")
        effects[gene] = (polarity * effect, se)
    return name, universe, effects, polarity


def _reml(y, v):
    """Minimize twice the restricted negative log likelihood including tau²=0."""
    # Center and rescale before optimization to keep the search tolerance relative.
    spread = float(np.ptp(y))
    if spread == 0:
        return 0.0
    scale = max(float(np.max(v)), spread**2)
    yy, vv = (y - y[0]) / math.sqrt(scale), v / scale

    def loss(tau):
        variance = vv + tau
        w = 1.0 / variance
        residual = yy - np.average(yy, weights=w)
        return float(np.sum(np.log(variance)) + np.log(w.sum()) + w @ residual**2)

    # Beyond k * range² the REML score is nonpositive. Use a dimensionless range.
    upper = len(y) * (spread / math.sqrt(scale)) ** 2
    fit = minimize_scalar(
        loss,
        bounds=(0, upper),
        method="bounded",
        options={"xatol": max(np.finfo(float).tiny, upper * 1e-12)},
    )
    if not fit.success:
        raise ValueError("REML optimization failed")
    return float(fit.x * scale) if fit.fun < loss(0) else 0.0


def _pool(y, se, method):
    k = len(y)
    v = np.square(se)
    w = 1 / v
    fx = float(np.average(y, weights=w))
    q = float(w @ (y - fx) ** 2)
    warning = None
    if k == 2:
        method, tau, mu, sd = "fixed_effect", 0.0, fx, 1 / math.sqrt(w.sum())
        dist = norm
        warning = "Only two cohorts; fixed-effect sensitivity only."
    else:
        if method == "DL":
            # Equivalent to sum(w) - sum(w²)/sum(w), without cancellation.
            c = 2 * np.sum(w[1:] * np.cumsum(w[:-1])) / w.sum()
            tau = max(0.0, float((q - (k - 1)) / c))
        else:
            tau = _reml(y, v)
        wr = 1 / (v + tau)
        mu = float(np.average(y, weights=wr))
        scale = float(wr @ (y - mu) ** 2) / (k - 1)
        if np.all(y == y[0]) or scale == 0:
            scale = 1.0
            warning = "Zero residual dispersion; modified HKSJ unit-scale safeguard."
        sd = math.sqrt(scale / wr.sum())
        dist = t(df=k - 1)
    radius = float(dist.ppf(0.975)) * sd
    p = float(2 * dist.sf(abs(mu) / sd))
    return {
        "method": method,
        "k": k,
        "pooled_effect": mu,
        "se": sd,
        "ci_95": [mu - radius, mu + radius],
        "ci_low": mu - radius,
        "ci_high": mu + radius,
        "I2": 100 * max(0.0, 1 - (k - 1) / q) if q else 0.0,
        "p_value": p,
        "tau2": tau,
        "Q": q,
        "Q_p_value": float(chi2.sf(q, k - 1)),
        "I2_percent": 100 * max(0.0, 1 - (k - 1) / q) if q else 0.0,
        "direction_concordance": float(np.mean(np.sign(y) == np.sign(mu))),
        "interval_method": "normal" if k == 2 else "HKSJ",
        "warning": warning,
    }


def _models(study_effects, primary):
    y, se = np.array(list(study_effects.values())).T
    k = len(y)
    methods = ["fixed_effect"] if k == 2 else ["REML", "DL"]
    fits = {method: _pool(y, se, method) for method in methods}
    selected = "fixed_effect" if k == 2 else primary
    loso = []
    for i, study in enumerate(study_effects):
        row = {"omitted_study": study, "k": k - 1, "estimates": {}}
        if k > 2:
            keep = np.arange(k) != i
            for method in ["fixed_effect"] if k == 3 else methods:
                fit = _pool(y[keep], se[keep], method)
                row["estimates"][method] = {
                    "pooled_effect": fit["pooled_effect"],
                    "ci_95": fit["ci_95"],
                    "tau2": fit["tau2"],
                }
        else:
            row["reason"] = "fewer than two remaining studies"
        loso.append(row)
    return {
        "status": "fitted",
        "models": fits,
        "selected_model": selected,
        "leave_one_study_out": loso,
        **{
            k: fits[selected][k]
            for k in (
                "pooled_effect",
                "se",
                "ci_low",
                "ci_high",
                "p_value",
                "Q",
                "Q_p_value",
                "I2",
                "tau2",
                "direction_concordance",
            )
        },
    }


def _gene_row(gene, studies, primary):
    observed = {s: e[gene] for s, _, e, _ in studies if gene in e}
    row = {
        "gene_id": gene,
        "k": len(observed),
        "studies": list(observed),
        "absent_from_universe": [s for s, u, _, _ in studies if gene not in u],
        "missing_estimates": [
            s for s, u, e, _ in studies if gene in u and gene not in e
        ],
        "q_value": None,
    }
    if len(observed) < 2:
        row.update(status="insufficient_studies", p_value=None)
    else:
        try:
            with np.errstate(over="raise", invalid="raise", divide="raise"):
                fitted = _models(observed, primary)
            json.dumps(fitted, allow_nan=False)
            row.update(fitted)
        except (
            FloatingPointError,
            OverflowError,
            ZeroDivisionError,
            ValueError,
        ) as exc:
            row.update(status="fit_failed", p_value=None, reason=str(exc))
    return row


MAX_OUTPUT = 256 << 20
INLINE_LIMIT = 512 << 10


def _line(row):
    return (json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n").encode()


def _write_rows(path, genes, studies, primary):
    """Spool fitted rows; BH requires all fitted p-values, not all LOSO tables."""
    families: dict[str, list[float]] = {"REML": [], "DL": []}
    with path.open("xb") as stream:
        for gene in sorted(genes):
            row = _gene_row(gene, studies, primary)
            if row["status"] == "fitted":
                for method, pvalues in families.items():
                    fit = row["models"][method if row["k"] > 2 else "fixed_effect"]
                    pvalues.append(fit["p_value"])
            line = _line(row)
            if stream.tell() + len(line) > MAX_OUTPUT:
                raise ValueError("cohort meta-analysis exceeds the output budget")
            stream.write(line)
    if not families["REML"]:
        raise ValueError("no estimable genes with at least two valid studies")
    return {method: iter(bh_adjust(p)) for method, p in families.items()}


def _attach_q(row, families, primary):
    if row["status"] != "fitted":
        return
    for method, adjusted in families.items():
        fit = row["models"][method if row["k"] > 2 else "fixed_effect"]
        q = next(adjusted)
        fit.setdefault("q_value_by_family", {})[method] = q
        if method == primary or fit["method"] != "fixed_effect":
            fit["q_value"] = q
        if method == primary:
            row["q_value"] = q


def _export(genes, studies, primary, outputs):
    dest = outputs / "cohort-meta.jsonl"
    if dest.exists():
        raise ValueError("cohort_meta requires a fresh output")
    counts: dict[str, int] = {}
    digest, preview, inline = hashlib.sha256(), [], True
    with TemporaryDirectory(dir=outputs) as scratch:
        interim, stage = Path(scratch) / "fits", Path(scratch) / dest.name
        families = _write_rows(interim, genes, studies, primary)
        with interim.open("rb") as source, stage.open("xb") as sink:
            for line in source:
                row = json.loads(line)
                _attach_q(row, families, primary)
                line = _line(row)
                counts[row["status"]] = counts.get(row["status"], 0) + 1
                if sink.tell() + len(line) > MAX_OUTPUT:
                    raise ValueError("cohort meta-analysis exceeds the output budget")
                sink.write(line)
                digest.update(line)
                if inline and sink.tell() <= INLINE_LIMIT:
                    preview.append(row)
                else:
                    inline = False
                    preview.clear()
        size = stage.stat().st_size
        stage.rename(dest)
    return {
        "artifact": dest.name,
        "sha256": digest.hexdigest(),
        "size_bytes": size,
        "row_counts": counts,
        "rows_inline": inline,
        "rows": preview,
    }


def execute(
    operation: str, inputs: dict[str, Path], parameters: dict, outputs: Path
) -> dict:
    if operation != "cohort_meta" or set(inputs) != {"studies"}:
        raise ValueError("cohort_meta requires the bound studies JSON")
    _fields(
        parameters,
        (
            "gene_universe",
            "numerator",
            "denominator",
            "estimator",
            "offline_only",
            "classification",
        ),
    )
    contrast = _direction(parameters)
    policy = parameters.get("gene_universe")
    primary = parameters.get("estimator", "REML")
    if policy not in ("shared", "union") or primary not in ("REML", "DL"):
        raise ValueError("declare shared/union gene_universe and REML/DL estimator")
    raw = read_bounded_file(inputs["studies"], 32 << 20)
    document = decode_receipt_json(raw)
    _fields(document, ("studies",))
    source = document.get("studies")
    if not isinstance(source, list) or len(source) < 2:
        raise ValueError("at least two independent studies required")
    bases = {_effect_basis(record) for record in source}
    if len(bases) != 1:
        raise ValueError("all studies must use a common effect scale and unit")
    scale, unit = bases.pop()
    studies = [_study(record, contrast) for record in source]
    if len({s[0] for s in studies}) != len(studies):
        raise ValueError("duplicate study_id")
    universe = (set.intersection if policy == "shared" else set.union)(
        *(u for _, u, _, _ in studies)
    )
    result = {
        "status": "completed",
        "schema_version": "devbench.cohort-meta/1",
        "studies_sha256": hashlib.sha256(raw).hexdigest(),
        "estimator": primary,
        "gene_universe": policy,
        "direction": list(contrast),
        "effect_scale": scale,
        "effect_unit": unit,
        "polarity_by_study": {s: p for s, _, _, p in studies},
        "clinical_release_allowed": False,
        "assumptions": ["Independent cohorts", "Signed effects on a common scale"],
    }
    if len(_line(result)) > INLINE_LIMIT - 4096:
        raise ValueError("cohort metadata exceeds the compact receipt budget")
    return dict(result, **_export(universe, studies, primary, outputs))
