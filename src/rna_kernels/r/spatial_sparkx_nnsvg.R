# Per-section paired spatial tests. Input matrices remain genes by spots throughout.
args <- commandArgs(trailingOnly = TRUE)
stopifnot(length(args) == 4L)
stage <- args[1]
output <- args[2]
want_nnsvg <- identical(args[3], "yes")
allow_projection <- identical(args[4], "allow_projection")
suppressPackageStartupMessages(library(Matrix))
options(digits = 17)
spots <- arrow::read_parquet(file.path(stage, "spots.parquet"))
genes <- as.character(arrow::read_parquet(file.path(stage, "genes.parquet"))$gene_id)
counts <- as(readMM(file.path(stage, "counts.mtx")), "CsparseMatrix")
stopifnot(nrow(counts) == length(genes), ncol(counts) == nrow(spots),
          !anyDuplicated(genes), !anyDuplicated(spots$spot_id),
          all(is.finite(counts@x)), all(counts@x >= 0), all(counts@x == floor(counts@x)),
          all(is.finite(spots$x)), all(is.finite(spots$y)))
rownames(counts) <- genes
colnames(counts) <- as.character(spots$spot_id)
has_spark <- requireNamespace("SPARK", quietly = TRUE)
has_nn <- requireNamespace("nnSVG", quietly = TRUE)
# Missing fits remain missing; BH retains the entire declared family size.
track <- function(p = numeric(), reason = "unestimable_gene") {
    stopifnot(!anyDuplicated(names(p)), all(names(p) %in% genes))
    all_p <- unname(p[match(genes, names(p))])
    invalid <- !is.finite(all_p) | all_p < 0 | all_p > 1
    all_p[invalid] <- NA_real_
    all_q <- p.adjust(all_p, "BH", n = length(genes))
    setNames(lapply(seq_along(genes), function(i) list(
        p_value = all_p[i], q_value = all_q[i],
        missing_reason = if (invalid[i]) reason else NULL
    )), genes)
}
coordinate_mode <- function(coords) {
    if (!has_spark) return("unavailable")
    singular <- function(z) {
        gram <- crossprod(scale(z, scale = FALSE))
        !all(is.finite(gram)) || rcond(gram) <= .Machine$double.eps
    }
    if (singular(coords)) return("singular_projection")
    transform_axis <- getFromNamespace("transloc_func", "SPARK")
    for (kernel in c("gaussian", "cosine")) {
        for (scale_ix in seq_len(5)) {
            z <- apply(coords, 2L, transform_axis, lker = scale_ix, transfunc = kernel)
            if (singular(z)) return(if (allow_projection) "single" else "singular_mixture")
        }
    }
    "mixture"
}
spark_track <- function(values, coords, mode) {
    if (!has_spark) return(track(reason = "R_package_SPARK_unavailable"))
    if (mode %in% c("singular_projection", "singular_mixture")) return(track(reason = mode))
    tryCatch({
        fit <- SPARK::sparkx(values, scale(coords, scale = FALSE), numCores = 1, option = mode, verbose = FALSE)
        p <- setNames(fit$res_mtest$combinedPval, rownames(fit$res_mtest))
        track(p)
    }, error = function(e) track(reason = paste0("sparkx_fit_failed: ", conditionMessage(e))))
}
condition_nb <- function(y, depth) {
    # Estimate each gene's baseline and NB2 dispersion using only its tissue section.
    rate <- rowSums(y) / sum(depth)
    mu <- outer(rate, depth)
    phi <- pmax(0, rowSums((y - mu)^2 - mu) / rowSums(mu^2))
    resid <- (y - mu) / sqrt(mu + phi * mu^2)
    resid - apply(resid, 1L, min) + 1
}
run_section <- function(ix) {
    original_n <- length(ix)
    keep <- colSums(counts[, ix, drop = FALSE]) > 0
    omitted <- as.character(spots$spot_id[ix[!keep]])
    block <- spots[ix[1], , drop = FALSE]
    ix <- ix[keep]
    coords <- as.matrix(spots[ix, c("x", "y")])
    if (nrow(coords) > 0L && anyDuplicated(as.data.frame(coords))) stop("duplicate coordinates")
    raw <- counts[, ix, drop = FALSE]
    depth <- colSums(raw)
    mode <- "not_fitted"
    reason <- NULL
    if (length(ix) < 4L) reason <- "fewer_than_four_nonempty_spots"
    if (as.double(nrow(raw)) * ncol(raw) > 5000000) reason <- "section_dense_work_limit"
    empty_rho <- as.list(setNames(rep(NA_real_, length(genes)), genes))
    rho <- empty_rho
    if (!is.null(reason)) {
        unadjusted <- adjusted <- nn <- track(reason = reason)
    } else {
        mode <- coordinate_mode(coords)
        y <- as.matrix(raw)
        positive <- rowSums(raw) > 0
        changing <- apply(y, 1L, function(v) diff(range(v)) > 0)
        if (any(changing) && diff(range(depth)) > 0) {
            rho[changing] <- as.list(as.numeric(cor(t(y[changing,,drop=FALSE]), depth, method = "spearman")))
        }
        unadjusted <- spark_track(raw, coords, mode)
        adjusted <- if (any(positive)) spark_track(condition_nb(y[positive,,drop=FALSE], depth), coords, mode) else track()
        nn <- if (!want_nnsvg) track(reason = "nnsvg_not_requested") else if (original_n > 10000L) {
            track(reason = "nnsvg_10000_spot_limit")
        } else if (!has_nn) track(reason = "R_package_nnSVG_unavailable") else tryCatch({
            norm <- log1p(sweep(y[changing,,drop=FALSE], 2L, depth, "/") * 10000)
            set.seed(1L)
            fit <- nnSVG::nnSVG(norm, spatial_coords = coords, n_threads = 1L,
                                  order = if (ncol(norm) <= 65L) "Sum_coords" else "AMMD",
                                  verbose = FALSE)
            track(setNames(fit[, "pval"], rownames(fit)))
        }, error = function(e) track(reason = paste0("nnsvg_fit_failed: ", conditionMessage(e))))
    }
    called <- function(data) vapply(data, function(x) isTRUE(x$q_value <= 0.05), logical(1))
    collapsed <- genes[called(unadjusted) & vapply(adjusted, function(x) isTRUE(x$q_value > 0.05), logical(1))]
    rho_vec <- unlist(rho, use.names = TRUE)
    available <- collapsed[is.finite(rho_vec[collapsed])]
    representative <- if (length(available)) unname(rho_vec[available[which.max(abs(rho_vec[available]))]]) else NA_real_
    list(donor_id = as.character(block$donor_id), section_id = as.character(block$section_id),
         sparkx_kernel_mode = mode, n_spots = original_n, n_fitted_spots = length(ix), zero_library_spot_ids = as.list(omitted),
         sparkx_unadjusted = unadjusted, sparkx_depth_conditioned = adjusted, nnsvg = nn,
         gene_depth_correlations = rho, collapsed_gene_ids = as.list(collapsed),
         depth_correlation_rho = representative, capture_depth_confounded = isTRUE(abs(representative) > 0.6))
}
# Integer grouping avoids concatenating user-supplied donor and section identifiers.
group <- interaction(as.integer(factor(spots$donor_id)), as.integer(factor(spots$section_id)), drop = TRUE, sep = "\037")
sections <- unname(lapply(split(seq_len(nrow(spots)), group), run_section))
version_of <- function(p) if (requireNamespace(p, quietly = TRUE)) as.character(packageVersion(p)) else NULL
jsonlite::write_json(list(sections = sections, runtime = list(
    R = R.version.string, arch = R.version$arch, BLAS = unname(extSoftVersion()["BLAS"]),
    threads = Sys.getenv("OPENBLAS_NUM_THREADS"), SPARK = version_of("SPARK"),
    nnSVG = version_of("nnSVG"), Matrix = version_of("Matrix"), arrow = version_of("arrow"),
    CompQuadForm = version_of("CompQuadForm"))), output, na = "null", null = "null", digits = NA, auto_unbox = TRUE)
