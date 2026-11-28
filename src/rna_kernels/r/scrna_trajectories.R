# Mounted trajectories over one frozen lineage, or donor-level branch proportions.
args <- commandArgs(trailingOnly=TRUE)
stopifnot(length(args) == 1L)
setwd(args[[1L]])
cfg <- jsonlite::fromJSON("config.json")
op <- cfg$operation
test <- cfg$test
packages <- switch(op,
    scrna_lamian = "Lamian",
    scrna_tradeseq = "tradeSeq",
    scrna_condiments = if (test == "expression") c("condiments", "tradeSeq") else "condiments",
    stop("Unknown trajectory method"))
if (!all(vapply(packages, requireNamespace, logical(1), quietly=TRUE))) {
    quit(status=42)
}
versions <- setNames(lapply(packages, function(p) as.character(utils::packageVersion(p))), packages)
set.seed(cfg$seed)
m <- utils::read.csv("metadata.csv")
cells <- paste0("cell", seq_len(nrow(m)))
m$donor <- paste0("donor", m$donor)
arm <- factor(m$arm, levels=c(0, 1))
result <- function(name, p) {
    data.frame(index=seq_along(p), test=name, p_value=as.numeric(p))
}
if (op == "scrna_lamian" && test == "topology") {
    tab <- table(m$branch, m$donor)
    proportions <- prop.table(tab, margin=2L)
    design <- unique(m[, c("donor", "arm")])
    design <- design[match(colnames(proportions), design$donor), , drop=FALSE]
    # A constant branch is unestimable, and must not erase other branches.
    p <- vapply(seq_len(nrow(proportions)), function(i) {
        tryCatch(unname(Lamian::branchPropTest(proportions[i,,drop=FALSE], design,
                                               method="t.test")), error=function(e) NA_real_)
    }, numeric(1))
    rows <- result(test, p)
    transforms <- "Lamian branch proportion Welch tests on frozen branches, one proportion per donor."
} else if (op == "scrna_condiments" && test == "progression") {
    axis <- matrix(m$axis, ncol=1L)
    weights <- matrix(1, nrow(axis), 1L)
    res <- condiments::progressionTest(pseudotime=axis, cellWeights=weights,
        conditions=arm, method="KS", global=FALSE, lineages=TRUE)
    rows <- result(test, res$p.value)
    transforms <- "condiments weighted cell-level KS test on a frozen lineage; exploratory."
} else {
    counts <- methods::as(Matrix::readMM("counts.mtx"), "CsparseMatrix")
    genes <- paste0("gene", seq_len(nrow(counts)))
    dimnames(counts) <- list(genes, cells)
    if (op == "scrna_lamian") {
        # Lamian's expression model takes normalized continuous expression.
        mat <- log1p(as.matrix(counts %*% Matrix::Diagonal(x=1e4/Matrix::colSums(counts))))
        dimnames(mat) <- list(genes, cells)
        anno <- data.frame(cell=cells, sample=m$donor)
        design <- unique(m[,c("donor", "arm")])
        des <- data.frame(intercept=1, arm=design$arm, row.names=design$donor)
        axis <- stats::setNames(m$axis, cells)
        res <- Lamian::lamian_test(expr=mat, cellanno=anno, pseudotime=axis, design=des,
            test.type="variable", testvar=2L, test.method="chisq", ncores=1L, ncores.fit=1L,
            return.all.data=FALSE, fix.all.zero=FALSE)
        stats <- res$statistics
        stopifnot(setequal(rownames(stats), genes))
        rows <- result(test, stats[genes,"pval.chisq.trendDiff"])
        transforms <- "Lamian sample-covariate trend difference on log1p counts per 10,000; one design row per donor."
    } else {
        lineages <- seq_len(max(m$lineage))
        weights <- outer(m$lineage, lineages, "==") * 1
        dimnames(weights) <- list(cells, paste0("lineage", lineages))
        axis <- matrix(m$axis, nrow=nrow(m), ncol=length(lineages), dimnames=dimnames(weights))
        fixed <- grep("^fixed[0-9]+$", names(m), value=TRUE)
        nuisance <- if (length(fixed)) as.matrix(m[,fixed,drop=FALSE]) else NULL
        fit <- tradeSeq::fitGAM(counts=counts, pseudotime=axis, cellWeights=weights,
            conditions=arm, U=nuisance, nknots=cfg$knots, verbose=FALSE, parallel=FALSE, family="nb")
        ok <- SummarizedExperiment::rowData(fit)$tradeSeq$converged
        test_rows <- function(name, res) {
            stopifnot(setequal(rownames(res), genes), length(ok) == length(genes))
            p <- res[genes,"pvalue"]
            p[is.na(ok) | !ok] <- NA_real_
            result(name, p)
        }
        diff <- tradeSeq::conditionTest(fit)
        if (op == "scrna_tradeseq") {
            rows <- rbind(test_rows("association", tradeSeq::associationTest(fit)),
                          test_rows("condition", diff))
        } else {
            # condiments uses tradeSeq condition-specific smoothers for its expression step.
            rows <- test_rows("expression", diff)
        }
        transforms <- "Cell-level tradeSeq NB-GAM with library-size offset and condition-specific smooths; exploratory."
    }
}
jsonlite::write_json(list(rows=rows, package_versions=versions, transformations=as.list(transforms)),
                     "fit.json", dataframe="rows", auto_unbox=TRUE, na="null", digits=17)
