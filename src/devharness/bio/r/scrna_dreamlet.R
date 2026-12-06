# Fixed B1 scRNA pseudobulk driver: separation-safe QL F-test, preserved lib.sizes, studentized rank_fit.
run_b1 <- function(root, driver_dir, primary_only = NULL) {
cfg <- jsonlite::read_json(file.path(root, "config.json"), simplifyVector = TRUE)
if (is.null(primary_only)) primary_only <- isTRUE(cfg$primary_only)
meta <- read.csv(file.path(root, "metadata.csv"), stringsAsFactors = FALSE)
genes <- arrow::read_parquet(file.path(root, "genes.parquet"))$gene
rownames(meta) <- meta$profile
meta$donor <- factor(meta$donor)
meta$arm <- as.numeric(meta$arm)
for (cov in cfg$covariates) {
    if (is.character(meta[[cov]]) || is.logical(meta[[cov]])) meta[[cov]] <- factor(meta[[cov]])
}
matrix_input <- function(file, n) {
    x <- readBin(file.path(root, file), "double", n = cfg$genes * n, endian = "little")
    stopifnot(length(x) == cfg$genes * n)
    matrix(x, nrow = cfg$genes, dimnames = list(genes, NULL))
}
counts <- matrix_input("profiles.bin", cfg$profiles)
colnames(counts) <- meta$profile
cell_method <- cfg$method %in% c("nebula", "lemur")
needed <- unique(c("edgeR", "limma", if (cfg$method == "dreamlet") "dreamlet", if (cell_method) cfg$method))
if (!all(vapply(needed, requireNamespace, logical(1), quietly = TRUE))) quit(status = 42L)
stopifnot(packageVersion("edgeR") >= "4.0.0", packageVersion("edgeR") < "5.0.0")
if (cell_method) {
    source(file.path(driver_dir, "scrna_nebula_lemur.R"), local = TRUE)
    cells <- matrix_input("cells.bin", cfg$cells)
    colnames(cells) <- paste0("c", seq_len(ncol(cells)))
    membership <- readBin(file.path(root, "membership.bin"), "integer", n = cfg$cells, endian = "little")
    if (cfg$method == "lemur") {
        set.seed(cfg$seed)
        holdout <- rep(FALSE, ncol(cells))
        valid <- which(colSums(cells) > 0)
        profile_cells <- split(valid, membership[valid])
        if (any(lengths(profile_cells) < 4L)) stop("Too few cells for held-out split")
        for (idx in profile_cells) holdout[sample(idx, floor(length(idx) / 2))] <- TRUE
        latent_dim <- min(10L, cfg$genes - 1L, min(lengths(profile_cells) %/% 2L) - 1L)
    }
}
blank <- function(status = "filtered") {
    data.frame(gene = seq_along(genes), status = status, effect = NA_real_, se = NA_real_,
               lower = NA_real_, upper = NA_real_, p_value = NA_real_)
}
fixed_formula <- function(solver) {
    terms <- c("arm", unlist(cfg$covariates), if (cfg$design == "paired_fixed" && solver != "nebula") "donor")
    reformulate(terms)
}
moderated <- function(fit) {
    coef <- match("arm", colnames(fit$coefficients))
    tab <- if (inherits(fit, "MArrayLM2")) {
        variancePartition::topTable(fit, coef = coef, number = Inf, sort.by = "none", confint = TRUE)
    } else {
        limma::topTable(fit, coef = coef, number = Inf, sort.by = "none", confint = TRUE)
    }
    se <- fit$stdev.unscaled[rownames(tab), coef] * sqrt(fit$s2.post[match(rownames(tab), rownames(fit$coefficients))])
    data.frame(effect = tab$logFC, se = se, lower = tab$CI.L, upper = tab$CI.R,
               p_value = tab$P.Value, row.names = rownames(tab))
}
dreamlet_fit <- function(x_filtered, d, full_lib_sizes) {
    form <- fixed_formula("dreamlet")
    if (cfg$design == "mixed") form <- reformulate(c("arm", unlist(cfg$covariates), "(1|donor)"))
    sce <- SingleCellExperiment::SingleCellExperiment(
        assays = list(counts = x_filtered),
        colData = S4Vectors::DataFrame(profile = d$profile, population = "pop",
                                       lib_size = full_lib_sizes, row.names = d$profile)
    )
    pb <- dreamlet::aggregateToPseudoBulk(sce, sample_id = "profile", cluster_id = "population", verbose = FALSE)
    n <- SingleCellExperiment::int_colData(pb)$n_cells
    for (k in names(n)) n[[k]][] <- d[k, "cell_count"]
    SingleCellExperiment::int_colData(pb)$n_cells <- n
    SummarizedExperiment::colData(pb) <- S4Vectors::DataFrame(d[colnames(pb), , drop = FALSE])
    pre <- dreamlet::processAssays(pb, form, min.cells = 1, min.count = 0, min.samples = 1, min.prop = 0,
                                   norm.method = "TMM", lib.size = full_lib_sizes, quiet = TRUE)
    fit <- dreamlet::dreamlet(pre, form, robust = TRUE, min.cells = 1, quiet = TRUE)
    if (any(dreamlet::details(pre)$formDropsTerms) || any(dreamlet::details(fit)$formDropsTerms)) {
        stop("dreamlet dropped a frozen design term")
    }
    moderated(fit[["pop"]])
}
edger_fit <- function(y, design, trend) {
    fit <- edgeR::glmQLFit(y, design, legacy = FALSE, robust = TRUE, abundance.trend = trend,
                           dispersion = NULL, prior.count = 0.125)
    tested <- edgeR::glmQLFTest(fit, coef = "arm")
    j <- match("arm", colnames(design))
    dispersion <- rep_len(as.numeric(fit$dispersion), nrow(y))
    se <- vapply(seq_len(nrow(y)), function(i) {
        mu <- fit$fitted.values[i, ]
        weights <- mu / (1 + dispersion[i] * mu)
        covariance <- tryCatch(chol2inv(chol(crossprod(design, weights * design))),
                               error = function(e) NULL)
        if (is.null(covariance)) return(NA_real_)
        val <- sqrt(fit$s2.post[i] * covariance[j, j]) / log(2)
        if (!is.finite(val) || val > 50.0) NA_real_ else val
    }, numeric(1))
    effect <- fit$coefficients[, j] / log(2)
    crit <- qt(.975, tested$df.total)
    out <- data.frame(effect = effect, se = se, lower = effect - crit * se, upper = effect + crit * se,
                      p_value = tested$table$PValue, row.names = rownames(y))
    if (!is.null(fit$failed)) out[fit$failed %in% TRUE, ] <- NA_real_
    out
}
rank_fit <- function(y, design) {
    ranks <- t(apply(edgeR::cpm(y, log = TRUE), 1, rank))
    X0 <- design[, colnames(design) != "arm", drop = FALSE]
    target <- qr.resid(qr(X0), design[, "arm"])
    residuals <- t(qr.resid(qr(X0), t(ranks)))
    t_norm <- sum(target^2)
    df_res <- max(1L, nrow(design) - ncol(design))
    obs_score <- drop(residuals %*% target)
    rss_obs <- pmax(1e-12, rowSums(residuals^2) - (obs_score^2) / t_norm)
    t_obs <- abs(obs_score) / sqrt(rss_obs / df_res)
    exceed <- numeric(length(t_obs))
    for (i in seq_len(999L)) {
        perm_ix <- sample.int(ncol(ranks))
        perm_resid <- residuals[, perm_ix, drop = FALSE]
        resid_star <- t(qr.resid(qr(X0), t(perm_resid)))
        perm_score <- drop(perm_resid %*% target)
        rss_perm <- pmax(1e-12, rowSums(resid_star^2) - (perm_score^2) / t_norm)
        t_perm <- abs(perm_score) / sqrt(rss_perm / df_res)
        exceed <- exceed + (t_perm >= t_obs - 1e-10)
    }
    effect <- obs_score / t_norm
    se <- sqrt(rss_obs / df_res / t_norm)
    width <- qt(.975, df_res) * se
    data.frame(effect = effect, se = se, lower = effect - width, upper = effect + width,
               p_value = (exceed + 1) / 1000, row.names = rownames(y))
}
fit_one <- function(solver, omitted) {
    if (omitted %in% cfg$unsupported_pair_deletions) {
        stop("fewer_than_three_complete_population_pairs_after_donor_deletion")
    }
    set.seed(cfg$seed)
    d <- droplevels(meta[meta$profile_status == "observed" & as.character(meta$donor) != as.character(omitted), , drop = FALSE])
    if (min(colSums(table(d$donor, factor(d$arm, levels = 0:1)) > 0)) < 3) stop("insufficient biological replication")
    form <- fixed_formula(solver)
    design <- model.matrix(form, d)
    if (qr(design)$rank != ncol(design) || nrow(design) <= ncol(design) || kappa(design, exact = TRUE) > 1000)
        stop("non-estimable or confounded frozen design")
    x <- counts[, d$profile, drop = FALSE]
    full_lib_sizes <- colSums(x)
    y <- edgeR::normLibSizes(edgeR::DGEList(x), method = "TMM")
    keep <- edgeR::filterByExpr(y, design = design)
    out <- blank()
    if (!any(keep)) return(out)
    out$status[keep] <- "failed"
    y <- y[keep, , keep.lib.sizes = TRUE]
    result <- switch(solver,
        dreamlet = dreamlet_fit(x[keep, , drop = FALSE], d, full_lib_sizes),
        edger_v4 = edger_fit(y, design, nrow(y) >= 500L),
        limma_voom = moderated(limma::eBayes(limma::lmFit(limma::voom(y, design, plot = FALSE), design), robust = TRUE)),
        limma_voom_qw = moderated(limma::eBayes(limma::lmFit(limma::voomWithQualityWeights(y, design, plot = FALSE), design), robust = TRUE)),
        nebula = cell_fit(solver, d, keep, form),
        lemur = cell_fit(solver, d, keep, form),
        rank_permutation = rank_fit(y, design),
        stop("unsupported frozen fit"))
    ix <- match(rownames(result), genes)
    if (anyNA(ix) || anyDuplicated(ix)) stop("misaligned gene table")
    # Decouple finite effect + QL/LRT p_value from Wald SE so complete-separation hits survive.
    enough <- is.finite(result$effect) & is.finite(result$p_value)
    out[ix[enough], names(result)] <- result[enough, , drop = FALSE]
    out$status[ix[enough]] <- "estimated"
    out
}
errors <- list()
run <- function(solver, id) {
    ans <- tryCatch(fit_one(solver, id), error = function(e) {
        if (id == 0L) stop(e)
        errors[[as.character(id)]] <<- conditionMessage(e)
        blank("failed")
    })
    transform(ans, fit_id = as.integer(id), solver = solver)
}
outfile <- file.path(root, "fits.tsv")
options(digits = 17)
solvers <- if (primary_only) cfg$method else c(cfg$method, cfg$sensitivity, if (cfg$rank_sensitivity) "rank_permutation")
for (solver in solvers) {
    ids <- if (!primary_only && solver == cfg$method) c(0L, as.integer(as.character(unique(meta$donor[meta$profile_status == "observed"])))) else 0L
    for (id in ids) {
        table <- run(solver, id)
        fresh <- !file.exists(outfile)
        write.table(table, outfile, append = !fresh, col.names = fresh, row.names = FALSE, sep = "\t", quote = FALSE)
    }
}
jsonlite::write_json(list(versions = as.list(setNames(vapply(needed, function(p) as.character(packageVersion(p)), character(1)), needed)),
    lodo_errors = errors, filter = "filterByExpr", normalization = "TMM for pseudobulk"),
    file.path(root, "diagnostics.json"), auto_unbox = TRUE)
}

if (sys.nframe() == 0L) {
    driver_dir <- dirname(sub("^--file=", "", grep("^--file=", commandArgs(), value = TRUE)[1L]))
    run_b1(commandArgs(trailingOnly = TRUE)[[1L]], driver_dir)
}
