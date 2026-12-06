# Shared low-dimensional Arrow handoff. Cell identifiers are input row numbers.
load_milo_input <- function(root) {
    cfg <- jsonlite::fromJSON(file.path(root, "config.json"))
    p <- cfg$parameters
    design <- as.data.frame(arrow::read_parquet(file.path(root, "design.parquet")))
    design$condition <- factor(design$condition, levels=c(p$reference, p$test))
    design$donor <- factor(design$donor)
    if ("site" %in% names(design)) design$site <- factor(design$site)
    design$sample <- as.character(design$sample)
    rownames(design) <- design$sample
    ids <- integer(cfg$n_cells)
    embedding <- matrix(0, cfg$n_cells, p$d)
    offset <- 0L
    for (path in sort(Sys.glob(file.path(root, "emb-*.parquet")))) {
        chunk <- as.data.frame(arrow::read_parquet(path))
        ix <- offset + seq_len(nrow(chunk))
        embedding[ix, ] <- as.matrix(chunk[paste0("pc", seq_len(p$d))])
        ids[ix] <- chunk$sample_index
        offset <- offset + nrow(chunk)
    }
    stopifnot(offset == cfg$n_cells, all(ids %in% seq_len(nrow(design))))
    list(cfg=cfg, design=design, embedding=embedding, ids=ids)
}

milo_sce <- function(input, counts=NULL) {
    meta <- input$design[input$ids,,drop=FALSE]
    rownames(meta) <- as.character(seq_len(nrow(meta)))
    assays <- if (is.null(counts)) list() else list(counts=counts)
    sce <- SingleCellExperiment::SingleCellExperiment(assays=assays,
        colData=S4Vectors::DataFrame(meta), reducedDims=list(PCA=input$embedding))
    colnames(sce) <- rownames(meta)
    sce
}

milo_package_versions <- function(extra=character()) {
    n <- c("miloR", "edgeR", "arrow", "SingleCellExperiment", "BiocNeighbors", "igraph", extra)
    as.list(setNames(vapply(n, function(pkg) as.character(utils::packageVersion(pkg)), ""), n))
}

write_milo_fit <- function(fit, root) {
    jsonlite::write_json(fit, file.path(root, "fit.json"), na="null", digits=NA, auto_unbox=TRUE)
}

capture_milo_warnings <- function(expr) {
    notices <- character()
    fit <- withCallingHandlers(expr, warning=function(w) {
        text <- substr(conditionMessage(w), 1L, 300L)
        if (length(notices) < 32L && !(text %in% notices)) notices <<- c(notices, text)
    })
    fit$warnings <- as.list(notices)
    fit
}
