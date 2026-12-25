"""Build immutable requests for jobs.submit and execute them inside the selected sandbox."""

from __future__ import annotations

import os
import subprocess
import sys
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from ..models import Dependency, JobSpec, Refusal, canonical, parse, require
from . import sandbox

if TYPE_CHECKING:
    from ..guardrails.results import Family, Fit
    from ..guardrails.units import Observation, Roster


def run_code(
    script: str,
    *,
    language: Literal["python", "R"] = "python",
    inputs: dict[str, str] | None = None,
    exposures: tuple[str, ...] = (),
    **options: Any,
) -> JobSpec:
    """Scripts use cwd or RNA_WORK and RNA_INPUTS in either isolation mode."""
    require(language in ("python", "R") and script, "INVALID_SCRIPT")
    return JobSpec(
        method="run_code",
        inputs=inputs or {},
        parameters={"script": script, "language": language},
        dependencies=tuple(Dependency(parent_id=p, role="EXPOSURE") for p in exposures),
        **options,
    )


def run_de(
    *,
    inputs: dict[str, str],
    matrix: str,
    observations: list[Observation],
    metadata_node: str,
    provenance: Literal["verified_raw", "declared_raw", "expected_counts"],
    formula: str,
    contrast: dict[str, float] | list[float],
    aggregation_run_id: str | None = None,
    method: str = "pydeseq2",
    test: str = "auto",
    layer: str = "X",
    min_mean: float = 0,
    covariates: dict[str, dict[str, str | float]] | None = None,
    **options: Any,
) -> JobSpec:
    """Use library-keyed covariates. For pseudobulk supply one barcode-free
    row per unit/arm/time within one population, with a unique library alias per row.
    A freeze binds the whole specification.
    """
    dependencies = [Dependency(parent_id=metadata_node, role="METADATA")]
    if aggregation_run_id is not None:
        dependencies.append(Dependency(parent_id=aggregation_run_id, role="AGGREGATION"))
    return JobSpec(
        method="run_de",
        inputs=inputs,
        dependencies=tuple(dependencies),
        parameters={
            "matrix": matrix,
            "observations": [o.model_dump() for o in observations],
            "provenance": provenance,
            "layer": layer,
            "formula": formula,
            "contrast": cast(Any, contrast),
            "method": method,
            "test": test,
            "min_mean": min_mean,
            "covariates": cast(Any, covariates or {}),
        },
        **options,
    )


def aggregate_pseudobulk(
    *,
    inputs: dict[str, str],
    matrix: str,
    observations: list[Observation],
    roster: Roster,
    metadata_node: str,
    provenance: Literal["verified_raw", "declared_raw"],
    layer: str = "X",
    barcode_library: str | None = None,
    **options: Any,
) -> JobSpec:
    return JobSpec(
        method="aggregate_pseudobulk",
        inputs=inputs,
        dependencies=(Dependency(parent_id=metadata_node, role="METADATA"),),
        parameters={
            "matrix": matrix,
            "observations": [o.model_dump() for o in observations],
            "provenance": provenance,
            "layer": layer,
            "roster": roster.model_dump(mode="json"),
            "barcode_library": barcode_library,
        },
        **options,
    )


def _design(rows: list[Observation], p: dict[str, Any]) -> tuple[Any, Any]:
    import numpy as np
    import patsy  # type: ignore[import-untyped]

    from ..guardrails.design import _factor, check_design

    require(all(r.barcode is None for r in rows), "AGGREGATE_FIRST")
    # Aggregation preserves population, but the DE design cannot adjust for it.
    require(len({r.population for r in rows}) == 1, "MIXED_POPULATIONS")
    data: dict[str, Any] = {"unit": [r.unit for r in rows], "arm": [r.arm for r in rows]}
    for field in ("batch", "time", "block"):
        values = [getattr(r, field) for r in rows]
        if any(v is not None for v in values):
            data[field] = values
    extra = p["covariates"]
    for field, column in extra.items():
        require(field not in data and set(column) == {r.key for r in rows}, "KEY_MISMATCH")
        data[field] = [column[r.key] for r in rows]
    audit = check_design(p["formula"], data, p["contrast"])
    require(audit["valid"], ",".join(audit["issues"]))
    # Construct exactly PR 2's restricted LookupFactors, never evaluate a formula as Python.
    terms = [
        patsy.Term([_factor(f.code, data, {"unit", "arm", "batch"}) for f in term.factors])
        for term in patsy.ModelDesc.from_formula(p["formula"]).rhs_termlist
    ]
    require(any(t.factors for t in terms), "NO_PREDICTORS")
    matrix = patsy.dmatrix(patsy.ModelDesc([], terms), data, NA_action="raise")
    require(matrix.design_info.column_names == audit["columns"], "DESIGN_MISMATCH")
    return np.asarray(matrix), np.asarray(audit["contrast"])


def _lrt(y: Any, x: Any, reduced: Any, offsets: Any, dispersion: float) -> float:
    """One-contrast NB likelihood ratio, conditional on PyDESeq2's dispersion and offsets."""
    import numpy as np
    from scipy.stats import chi2  # type: ignore[import-untyped]
    from statsmodels.genmod.families import NegativeBinomial  # type: ignore[import-untyped]
    from statsmodels.genmod.generalized_linear_model import GLM  # type: ignore[import-untyped]

    from ..guardrails.results import NumericalFailure

    def likelihood(design: Any) -> float:
        model = GLM(y, design, family=NegativeBinomial(alpha=dispersion), offset=offsets)
        fit = model.fit()
        if not fit.converged or not np.isfinite(fit.llf):
            raise NumericalFailure("LRT nonconvergence")
        return float(fit.llf)

    statistic = 2 * (likelihood(x) - likelihood(reduced))
    if statistic < -1e-7:
        raise NumericalFailure("negative likelihood ratio")
    return float(chi2.sf(max(0.0, statistic), 1))


def _python(
    y: Any, x: Any, c: Any, genes: list[str], lrt: Any
) -> tuple[dict[str, Fit], dict[str, Any]]:
    import numpy as np
    import pandas as pd  # type: ignore[import-untyped]
    from scipy.linalg import null_space  # type: ignore[import-untyped]

    from ..guardrails.results import NumericalFailure, Trace

    with warnings.catch_warnings():
        from pydeseq2.dds import DeseqDataSet  # type: ignore[import-untyped]
        from pydeseq2.ds import DeseqStats  # type: ignore[import-untyped]

        warnings.simplefilter("error")
        index = [str(i) for i in range(len(x))]
        design = pd.DataFrame(x, index=index, columns=[f"x{i}" for i in range(x.shape[1])])
        require(np.any((y > 0).all(axis=0)), "NO_RATIO_GENES")
        dds = DeseqDataSet(
            counts=pd.DataFrame(y.astype("int64"), index=index, columns=genes),
            metadata=pd.DataFrame(index=index),
            design=design,
            size_factors_fit_type="ratio",
            refit_cooks=False,
            n_cpus=1,
            quiet=True,
        )
        # pandas 3.1 deprecates the upstream trend fitter's Series.drop(inplace=True).
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message=r"The inplace keyword in (Series|DataFrame)\.drop is deprecated",
                category=getattr(pd.errors, "Pandas4Warning", DeprecationWarning),
                module=r"pydeseq2\.dds",
            )
            dds.deseq2()
        stats = DeseqStats(
            dds, contrast=c, independent_filter=False, cooks_filter=True, quiet=True, n_cpus=1
        )
        stats.summary()
        sf = dds.obs["size_factors"].to_numpy()
        offsets = np.log(sf)
        reduced = x @ null_space(c[None, :])
        flags = dds.var[["_genewise_converged", "_MAP_converged", "_LFC_converged"]]
        ok = flags.fillna(False).all(axis=1).to_numpy()
        cooks = dds.var["_pvalue_cooks_outlier"].to_numpy()
        params = dds.var[
            ["genewise_dispersions", "fitted_dispersions", "MAP_dispersions", "dispersions"]
        ]
        estimates = stats.results_df[["log2FoldChange", "lfcSE", "pvalue"]].to_numpy()
        fits = {}
        for i, gene in enumerate(genes):
            trace = Trace("PyDESeq2+statsmodels:LRT" if lrt[i] else "PyDESeq2:Wald")
            if not ok[i] or cooks[i]:
                fits[gene] = trace.failed(
                    "Cook's outlier" if cooks[i] else "nonconvergence",
                    "COOKS" if cooks[i] else "NONCONVERGENCE",
                )
                continue
            try:
                for label, value in zip(params.columns, params.iloc[i], strict=True):
                    trace.number(label, value)
                effect, se, p = estimates[i]
                if lrt[i]:
                    p = _lrt(y[:, i].astype(float), x, reduced, offsets, float(params.iloc[i, -1]))
                fits[gene] = trace.estimated(effect, se, p)
            except (
                NumericalFailure,
                Warning,
                ArithmeticError,
                np.linalg.LinAlgError,
                ValueError,
            ) as exc:
                fits[gene] = Trace(trace.procedure).failed(str(exc))
        return fits, {
            "size_factors": sf.tolist(),
            "cooks_filter": True,
            "trend": dds.fit_type,
            "size_factor_method": "ratio",
        }


_R_HEADER = """
library(stats)
library(utils)
library(methods)
library(graphics)
library(grDevices)
library(datasets)
session <- function() writeLines(capture.output(sessionInfo()), ".session")
session()
options(error=function() {session(); quit(status=1)})
"""

R_ADAPTER = (
    _R_HEADER
    + """
options(warn=2, digits=17)
args <- commandArgs(trailingOnly=TRUE)
engine <- args[1]
y <- as.matrix(read.table("counts.tsv", header=FALSE, sep="\\t"))
x <- as.matrix(read.table("design.tsv", header=FALSE, sep="\\t"))
ct <- scan("contrast.tsv", quiet=TRUE)
lrt <- as.logical(scan("lrt.tsv", quiet=TRUE))
colnames(x) <- paste0("x", seq_len(ncol(x)))
null <- x %*% qr.Q(qr(matrix(ct)), complete=TRUE)[,-1,drop=FALSE]
if (engine == "DESeq2") {
    library(DESeq2)
    d <- DESeqDataSetFromMatrix(y, data.frame(row.names=seq_len(ncol(y))), design=x)
    d <- DESeq(d, full=x, quiet=TRUE, minReplicatesForReplace=Inf)
    z <- results(d, contrast=ct, independentFiltering=FALSE)
    if (any(lrt)) {
        colnames(null) <- paste0("reduced", seq_len(ncol(null)))
        fit <- nbinomLRT(d, full=x, reduced=null, quiet=TRUE)
        z$pvalue[lrt] <- results(fit, independentFiltering=FALSE)$pvalue[lrt]
    }
    effect <- z$log2FoldChange
    se <- z$lfcSE
    p <- z$pvalue
    p[!mcols(d)$betaConv] <- NA
    if (any(lrt)) p[lrt & !(mcols(fit)$fullBetaConv & mcols(fit)$reducedBetaConv)] <- NA
} else {
    library(edgeR)
    d <- calcNormFactors(DGEList(counts=y))
    if (engine == "limma-voom") {
        v <- voom(d, x, plot=FALSE)
        fit <- eBayes(contrasts.fit(lmFit(v, x), matrix(ct)))
        effect <- fit$coefficients[,1]
        se <- fit$stdev.unscaled[,1] * sqrt(fit$s2.post)
        p <- fit$p.value[,1]
    } else {
        d <- estimateDisp(d, x)
        fit <- glmQLFit(d, x, legacy=TRUE)
        posterior <- if (is.null(fit$s2.post)) fit$var.post else fit$s2.post
        z <- glmQLFTest(fit, contrast=ct)$table
        effect <- z$logFC
        p <- z$PValue
        if (!is.null(fit$failed)) p[fit$failed] <- NA
        if (any(lrt)) {
            lrfit <- glmFit(d, x)
            lr <- glmLRT(lrfit, contrast=ct)$table
            p[lrt] <- lr$PValue[lrt]
            effect[lrt] <- lr$logFC[lrt]
            if (!is.null(lrfit$failed)) p[lrt & lrfit$failed] <- NA
        }
        # GLM information on the log scale, with posterior QL variance for QLF rows.
        se <- vapply(seq_len(nrow(y)), function(i) {
            model <- if (lrt[i]) lrfit else fit
            mu <- model$fitted.values[i,]
            w <- mu / (1 + mu * model$dispersion[(i-1) %% length(model$dispersion)+1])
            v <- tryCatch(drop(crossprod(ct, solve(crossprod(x, x*w), ct))),
                          error=function(e) NA_real_)
            sqrt(v * if (lrt[i]) 1 else posterior[i])/log(2)
        }, 0.0)
    }
}
write.table(data.frame(effect, se, p), "fit.tsv", sep="\\t", row.names=FALSE, col.names=FALSE)
session()
"""
)


def _r(y: Any, x: Any, c: Any, genes: list[str], lrt: Any, method: str) -> dict[str, Fit]:
    import numpy as np

    from ..guardrails.results import NumericalFailure, Trace

    for name, values in (("counts", y.T), ("design", x), ("contrast", c), ("lrt", lrt)):
        np.savetxt(name + ".tsv", values, delimiter="\t", fmt="%.17g")
    path = Path("adapter.R")
    path.write_text(R_ADAPTER)
    subprocess.run([sandbox.executable("R"), "--vanilla", path, method], check=True)
    table = np.genfromtxt("fit.tsv", delimiter="\t", ndmin=2)
    require(table.shape == (len(genes), 3), "RESULT_MISMATCH")
    fits = {}
    regular = {"DESeq2": "Wald", "edgeR": "QLF", "limma-voom": "moderated-t"}[method]
    for i, gene in enumerate(genes):
        trace = Trace(method + ":" + ("LRT" if lrt[i] else regular))
        try:
            fits[gene] = trace.estimated(*table[i])
        except NumericalFailure:
            fits[gene] = trace.failed("R estimate unavailable")
    return fits


def _output(table: Any, audit: dict[str, Any]) -> None:
    import pyarrow.parquet as pq  # type: ignore[import-untyped]

    pq.write_table(table.replace_schema_metadata({"audit": canonical(audit)}), "results.parquet")


def _verify(family: Family, fits: dict[str, Fit], audit: dict[str, Any]) -> None:
    import pyarrow as pa
    from statsmodels.stats.multitest import multipletests  # type: ignore[import-untyped]

    from ..guardrails.results import verify_results

    # Independent implementations: statsmodels reports the family, PR 2 checks with SciPy.
    values = [1.0 if fits[g].p is None else fits[g].p for g in family.tested]
    q = multipletests(values, method="fdr_bh")[1]
    checked = verify_results(family, fits, dict(zip(family.tested, q.tolist(), strict=True)))
    rows = checked.pop("rows")
    fields = []
    for gene, row in rows.items():
        diagnostics = canonical(dict(row.pop("diagnostics")))
        fields.append({"gene": gene, **row, "diagnostics_json": diagnostics})
    _output(pa.Table.from_pylist(fields), {**audit, **checked})


def _governed(spec: JobSpec, inputs: Path) -> None:
    import numpy as np
    import pyarrow as pa
    from scipy import sparse  # type: ignore[import-untyped]

    from ..guardrails.counts import check_counts, permutation
    from ..guardrails.results import Trace, filter_genes
    from ..guardrails.units import Observation, Roster, check_units, pseudobulk_key
    from ..guardrails.units import aggregate_pseudobulk as aggregate

    p: dict[str, Any] = spec.parameters
    require(p["matrix"] in spec.inputs, "UNKNOWN_MATRIX")
    counts = check_counts(
        inputs / p["matrix"],
        provenance=p["provenance"],
        layer=p["layer"],
        metadata=parse((inputs / ".rna-metadata").read_bytes()),
    )
    rows = [Observation.model_validate(o) for o in p["observations"]]
    check_units(rows)
    audit: dict[str, Any] = {"counts": counts.audit.model_dump()}
    if spec.method == "aggregate_pseudobulk":
        summed, recovery = aggregate(
            counts,
            rows,
            Roster.model_validate_json(canonical(p["roster"])),
            barcode_library=p["barcode_library"],
        )
        array = summed.raw()
        array = array.toarray() if sparse.issparse(array) else array
        table = pa.table([summed.features, *array], names=["gene", *summed.observations])
        # The roster-checked key identifies the group. Keep the remaining
        # biological bindings alongside it, even for multi-library sums.
        groups = {pseudobulk_key(r): [r.block, r.specimen, r.batch] for r in rows}
        _output(table, {**audit, "recovery": recovery.model_dump(), "pseudobulk": groups})
        return

    require(spec.method == "run_de", "UNKNOWN_METHOD")
    method, test = p["method"], p["test"]
    tests = {
        "pydeseq2": ("auto", "wald", "lrt"),
        "DESeq2": ("auto", "wald", "lrt"),
        "edgeR": ("auto", "qlf", "lrt"),
        "limma-voom": ("auto", "moderated-t"),
    }
    require(test in tests.get(method, ()), "UNSUPPORTED_TEST")
    if counts.audit.provenance == "expected_counts":
        require(method == "limma-voom", "EXPECTED_COUNTS_REQUIRE_VOOM")
    keys = tuple(r.key for r in rows)
    path = inputs / p["matrix"]
    if path.suffix.lower() == ".parquet" and any(":" in k for k in counts.observations):
        import pyarrow.parquet as pq

        # Never parse a composite ID as a library. Rebuild it from the
        # validated components and match the original group bindings.
        metadata = pq.read_schema(path).metadata or {}
        source = parse(metadata.get(b"audit", b"{}"))
        keys = tuple(pseudobulk_key(r) for r in rows)
        groups = {k: [r.block, r.specimen, r.batch] for k, r in zip(keys, rows, strict=True)}
        require(isinstance(source, dict) and source.get("pseudobulk") == groups, "KEY_MISMATCH")
        ancestry = source.get("counts")
        require(
            isinstance(ancestry, dict)
            and ancestry.get("route") == "COUNT-1"
            and ancestry.get("provenance") == p["provenance"],
            "COUNT_ANCESTRY",
        )
    order = permutation(keys, counts.observations)
    x, contrast = _design(rows, p)
    y = counts.matrix[list(order)]
    y = y.toarray() if sparse.issparse(y) else y
    require(int(y.max()) <= (2**31 - 1 if method == "DESeq2" else 2**53 - 1), "COUNT_OVERFLOW")
    family = filter_genes(counts.features, y, min_mean=p["min_mean"])
    require(family.m_tested, "EMPTY_FAMILY")
    tested = set(family.tested)
    active = [i for i, g in enumerate(counts.features) if g in tested and y[:, i].any()]
    fits = {g: Trace("none").failed("all zero", "UNAVAILABLE") for g in family.tested}
    if active:
        genes = [counts.features[i] for i in active]
        block = y[:, active]
        lrt = np.full(len(genes), test == "lrt")
        unsupported = []
        if method != "limma-voom" and test != "lrt":
            for i in np.flatnonzero((block == 0).any(axis=0)):
                if np.linalg.matrix_rank(x[block[:, i] > 0]) < x.shape[1]:
                    if test == "auto":
                        lrt[i] = True
                    else:
                        unsupported.append(genes[i])
        try:
            if method == "pydeseq2":
                results, info = _python(block, x, contrast, genes, lrt)
                audit.update(info)
            else:
                results = _r(block, x, contrast, genes, lrt, method)
            fits.update(results)
        except (Warning, ArithmeticError, np.linalg.LinAlgError) as exc:
            for gene in genes:
                fits[gene] = Trace(method).failed(str(exc))
        # Retain the full block for joint normalization and dispersion estimation.
        # A frozen Wald/QLF test cannot report an estimate on deficient support.
        for gene in unsupported:
            fits[gene] = Trace(fits[gene].reference).failed(
                "complete separation", "DEFICIENT_POSITIVE_SUPPORT"
            )
    _verify(family, fits, audit)
    if not any(f.status == "estimated" for f in fits.values()):
        raise Refusal("NO_ESTIMATES")


def _execute() -> None:
    from .jobs import versions

    inputs = Path(os.environ["RNA_INPUTS"])
    spec = JobSpec.model_validate_json((inputs / ".rna-spec").read_bytes())
    if spec.isolation == "oci":
        Path(".versions").write_text(canonical(versions()))
    if spec.method == "run_code":
        script = str(spec.parameters["script"])
        if spec.parameters["language"] == "python":
            Path(".script.py").write_text(script)
            os.execv(sys.executable, [sys.executable, "-I", ".script.py"])
        path = sandbox.executable("R")
        Path(".script.R").write_text(_R_HEADER + "\n" + script + "\nsession()\n")
        os.execv(path, [str(path), "--vanilla", ".script.R"])
    try:
        _governed(spec, inputs)
    except Refusal as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(42) from exc


if __name__ == "__main__":
    _execute()
