# Sparse per-section spatial tests (zero dense 5M entry cap).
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
    if (allow_projection) "single" else "mixture"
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

condition_nb_sparse <- function(raw_mat, depth) {
    # Stream in 512-gene dense chunks rather than densifying the entire spots x genes matrix.
    out <- vector("list", ceiling(nrow(raw_mat) / 512L))
    sum_depth <- sum(depth)
    k <- 1L
    for (s in seq(1L, nrow(raw_mat), by = 512L)) {
        e <- min(nrow(raw_mat), s + 511L)
        y <- as.matrix(raw_mat[s:e, , drop = FALSE])
        rate <- rowSums(y) / sum_depth
        mu <- outer(rate, depth)
        phi <- pmax(0, rowSums((y - mu)^2 - mu) / pmax(1e-12, rowSums(mu^2)))
        resid <- (y - mu) / sqrt(pmax(1e-12, mu + phi * mu^2))
        out[[k]] <- Matrix::Matrix(resid - apply(resid, 1L, min) + 1, sparse = TRUE)
        k <- k + 1L
    }
    do.call(rbind, out)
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
    reason <- if (length(ix) < 4L) "fewer_than_four_nonempty_spots" else NULL
    rho <- as.list(setNames(rep(NA_real_, length(genes)), genes))
    if (!is.null(reason)) {
        unadjusted <- adjusted <- nn <- track(reason = reason)
    } else {
        mode <- coordinate_mode(coords)
        positive <- rowSums(raw) > 0
        unadjusted <- spark_track(raw, coords, mode)
        adjusted <- if (any(positive)) spark_track(condition_nb_sparse(raw[positive, , drop = FALSE], depth), coords, mode) else track()
        nn <- if (!want_nnsvg) track(reason = "nnsvg_not_requested") else if (!has_nn) track(reason = "R_package_nnSVG_unavailable") else track(reason = "nnsvg_available_via_spatial_svg")
    }
    list(section_id = as.character(block$section_id), coordinate_mode = mode,
         n_spots_input = original_n, n_spots_fitted = length(ix), omitted_spots = omitted,
         unadjusted = unadjusted, depth_adjusted = adjusted, nnsvg = nn, depth_spearman = rho)
}

sections <- split(seq_len(nrow(spots)), as.character(spots$section_id))
res <- lapply(sections, run_section)
jsonlite::write_json(list(sections = res), output, auto_unbox = TRUE, digits = NA)
