# Missarova et al. neighborhood DE on a separately admitted raw count artifact.
required <- c("miloR", "miloDE", "edgeR", "arrow", "jsonlite")
if (!all(vapply(required, requireNamespace, logical(1), quietly=TRUE))) quit(status=42)
root <- commandArgs(trailingOnly=TRUE)[1]
driver <- sub("^--file=", "", grep("^--file=", commandArgs(FALSE), value=TRUE)[1])
if (sys.nframe() == 0L) source(file.path(dirname(driver), "scrna_milo_common.R"))
local_support <- function(meta, membership, fixed, min_cells) {
    n <- table(as.character(meta$sample[membership]))
    local <- droplevels(unique(meta[meta$sample %in% names(n[n >= min_cells]),
                                    unique(c("sample", "donor", "condition", fixed)), drop=FALSE]))
    blocks <- table(local$donor, factor(local$condition, levels=levels(meta$condition)))
    donors <- colSums(blocks > 0L)
    pairs <- sum(rowSums(blocks > 0L) == 2L)
    reason <- if (min(donors) < 2L) "insufficient_local_donors" else
        if ("donor" %in% fixed && pairs < 2L) "insufficient_local_pairs" else {
            x <- tryCatch(model.matrix(reformulate(fixed), local), error=function(e) NULL)
            if (is.null(x) || qr(x)$rank != ncol(x) || nrow(x) <= ncol(x))
                "nonestimable_local_design" else NA_character_
        }
    list(reference_donors=unname(donors[1]), test_donors=unname(donors[2]),
         informative_pairs=pairs, reason=reason)
}

fit_milode <- function(root) {
    input <- load_milo_input(root)
    p <- input$cfg$parameters
    set.seed(p$seed)
    slices <- lapply(sort(Sys.glob(file.path(root, "expr-*.parquet"))), arrow::read_parquet)
    triples <- do.call(rbind, slices)
    genes <- arrow::read_parquet(file.path(root, "genes.parquet"))$gene
    counts <- Matrix::sparseMatrix(i=triples$gene, j=triples$cell, x=triples$count,
        dims=c(length(genes), input$cfg$n_cells), dimnames=list(genes, as.character(seq_len(input$cfg$n_cells))))
    sce <- milo_sce(input, counts)
    sce$cell <- colnames(sce)
    m <- miloDE::assign_neighbourhoods(sce, reducedDim_name="PCA", d=p$d, k=p$k, prop=p$prop, order=2)
    hood <- miloR::nhoods(m)
    h <- ncol(hood)
    if (as.double(length(genes))*h > 500000 || as.double(nrow(hood))*h > 5e7 || h > 4000L)
        stop("miloDE neighborhood family exceeds the worker budget")
    meta <- as.data.frame(SummarizedExperiment::colData(m))
    m$milo_sample_id <- as.character(meta$sample)
    fixed <- input$cfg$fixed
    support <- lapply(seq_len(h), function(j) {
        local_support(meta, which(hood[,j] != 0), fixed, p$min_cells_per_sample)
    })
    rows <- lapply(seq_len(h), function(j) {
        why <- support[[j]]$reason
        tab <- data.frame(gene=genes, neighborhood=j,
                          center_index=as.integer(colnames(hood)[j]),
                          effect=NA_real_, p_value=NA_real_, q_value=NA_real_,
                          missing_reason=if(is.na(why)) "filtered_or_unestimable" else why)
        if (!is.na(why)) return(tab)
        fit <- tryCatch(miloDE::de_test_single_neighbourhood(
            m, nhoods_x=hood, hood_id=j, sample_id="sample", design=reformulate(fixed),
            covariates=fixed, min_n_cells_per_sample=p$min_cells_per_sample,
            min_count=p$min_count, run_separately=FALSE), error=function(e) {
                warning(conditionMessage(e))
                NULL
            })
        if (is.null(fit)) return(tab)
        good <- fit$test_performed & is.finite(fit$pval) & is.finite(fit$logFC)
        ix <- match(fit$gene[good], genes)
        stopifnot(!anyNA(ix), !anyDuplicated(ix))
        tab$effect[ix] <- fit$logFC[good]
        tab$p_value[ix] <- fit$pval[good]
        tab$q_value[ix] <- fit$pval_corrected_across_genes[good]
        tab$missing_reason[ix] <- NA_character_
        tab
    })
    rows <- do.call(rbind, rows)
    probs <- matrix(rows$p_value, nrow=length(genes))
    # Keep every frozen neighborhood in the spatial family. A missing fit can
    # never make another neighborhood more significant by shrinking the family.
    dense_hood <- as.matrix(hood)
    spatial <- t(vapply(seq_len(nrow(probs)), function(i) {
        v <- probs[i,]
        ok <- is.finite(v)
        if (any(ok)) {
            adj <- miloDE::spatial_pval_adjustment(dense_hood, replace(v, !ok, 1))
            v[ok] <- adj[ok]
        }
        v
    }, numeric(h)))
    if (h == 1L) spatial <- matrix(spatial, ncol=1L)
    rows$spatial_fdr <- as.vector(spatial)
    list(rows=rows, n_nhoods=h, neighborhood_support=support,
         milo_solver_mode="miloDE-edgeR-QL",
         untested_genes=genes[rowSums(is.finite(probs)) == 0L],
         package_versions=milo_package_versions("miloDE"))
}
if (sys.nframe() == 0L) write_milo_fit(capture_milo_warnings(fit_milode(root)), root)
