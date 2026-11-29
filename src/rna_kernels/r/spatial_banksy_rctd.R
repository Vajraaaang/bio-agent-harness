# Native Bioconductor workers. Python verifies stage digests and mask safety first.
args <- commandArgs(trailingOnly = TRUE)
stopifnot(length(args) == 2L)
stage <- args[[1]]
work <- args[[2]]
config <- jsonlite::read_json(file.path(work, "request.json"), simplifyVector = TRUE)
set.seed(config$seed)
read_rows <- function(root, name) as.data.frame(arrow::read_parquet(file.path(root, name)))
read_counts <- function(root, genes, cells) {
    mat <- methods::as(Matrix::readMM(file.path(root, "counts.mtx")), "CsparseMatrix")
    dimnames(mat) <- list(genes, cells)
    mat
}
version <- function(package) as.character(utils::packageVersion(package))
spots <- read_rows(stage, "spots.parquet")
ids <- spots$spot_id
rownames(spots) <- ids
genes <- read_rows(stage, "genes.parquet")$gene_id
counts <- read_counts(stage, genes, ids)
coords <- as.matrix(spots[, c("x", "y")])
stopifnot(all(Matrix::colSums(counts) > 0))
spe <- SpatialExperiment::SpatialExperiment(
    assays = list(counts = counts), colData = S4Vectors::DataFrame(spots),
    spatialCoords = coords
)
if (config$method == "banksy") {
    if (!("lazy" %in% names(formals(Banksy::runBanksyPCA))))
        stop("Banksy lacks lazy neighborhood PCA")
    mask_groups <- data.table::as.data.table(spots[, c("donor_id", "section_id", "tissue_mask_id")])
    mask_groups[, group_id := .GRP, by = c("donor_id", "section_id", "tissue_mask_id")]
    spe$mask_group <- as.character(mask_groups$group_id)
    depths <- Matrix::colSums(counts)
    norm <- counts %*% Matrix::Diagonal(x = median(depths) / depths)
    dimnames(norm) <- dimnames(counts)
    SummarizedExperiment::assay(spe, "normcounts") <- norm
    npcs <- min(20L, nrow(spe) - 1L, ncol(spe) - 1L)
    stopifnot(npcs >= 2L)
    spe <- Banksy::runBanksyPCA(
        spe, assay_name = "normcounts", group = "mask_group", k_geom = config$k_neighbors,
        npcs = npcs, lambda = 0.8, lazy = TRUE, num_cores = 1L, seed = config$seed
    )
    embedding <- "PCA_M0_lam0.8"
    use_harmony <- length(unique(spe$section_id)) > 1L
    if (use_harmony) {
        corrected <- harmony::RunHarmony(
            data_mat = SingleCellExperiment::reducedDim(spe, embedding),
            meta_data = spots, vars_use = "section_id", verbose = FALSE
        )
        embedding <- "Harmony_BANKSY"
        SingleCellExperiment::reducedDim(spe, embedding) <- corrected
    }
    before <- names(SummarizedExperiment::colData(spe))
    spe <- Banksy::clusterBanksy(
        spe, dimred = embedding, ndims = npcs, algo = "leiden",
        k_neighbors = min(20L, ncol(spe) - 1L), seed = config$seed
    )
    new_label <- setdiff(names(SummarizedExperiment::colData(spe)), before)
    stopifnot(length(new_label) == 1L)
    domains <- as.character(SummarizedExperiment::colData(spe)[[new_label]])
    stopifnot(length(domains) == length(ids), !anyNA(domains))
    result <- list(
        assignments = setNames(as.list(domains), ids),
        diagnostics = list(Banksy = version("Banksy"), harmony_used = use_harmony,
            harmony_version = if (use_harmony) version("harmony") else NULL,
            lazy = TRUE, lambda = 0.8, npcs = npcs, k_neighbors = config$k_neighbors,
            neighborhood = "donor/section/mask grouped, all candidate segments covered",
            embedding = embedding, normalization = "median-depth library scaling")
    )
} else if (config$method == "rctd") {
    # The Bioconductor implementation normally retrieves five likelihood tables.
    # Bind its unmodified lookup to checksum-pinned local files for this R process.
    q_root <- Sys.getenv("SPACEXR_Q_DIR", "/opt/rna/spacexr-q")
    q_paths <- file.path(q_root, sprintf("Q_mat_%d.rds", 1:5))
    if (!all(file.exists(q_paths))) stop("offline spacexr likelihood tables unavailable")
    BiocFileCache::setBFCOption("CACHE", file.path(tempdir(), "spacexr-cache"))
    cache <- BiocFileCache::BiocFileCache(ask = FALSE)
    q_base <- "https://mghp.osn.xsede.org/bir190004-bucket01/BiocRCTD"
    for (path in q_paths) {
        BiocFileCache::bfcadd(cache, rname = paste0(q_base, "/", basename(path)),
                              fpath = path, rtype = "local", action = "asis")
    }
    ref <- config$reference
    cells <- read_rows(ref, "cells.parquet")
    ref_genes <- read_rows(ref, "genes.parquet")$gene_id
    ref_matrix <- read_counts(ref, ref_genes, cells$cell_id)
    ref_sce <- SummarizedExperiment::SummarizedExperiment(
        assays = list(counts = ref_matrix),
        colData = S4Vectors::DataFrame(cell_type = factor(cells$cell_type),
                                       row.names = cells$cell_id)
    )
    weights <- list()
    omitted <- list()
    native_sums <- list()
    calls <- list()
    convergence <- list()
    for (section in unique(spots$section_id)) {
        section_ids <- ids[spots$section_id == section]
        fit <- spacexr::createRctd(spe[, section_ids], ref_sce)
        pred <- spacexr::runRctd(fit, rctd_mode = config$rctd_mode, max_cores = 1L)
        w <- as.matrix(SummarizedExperiment::assay(pred, "weights"))
        stopifnot(all(is.finite(w)), all(w >= 0))
        info <- as.data.frame(SummarizedExperiment::colData(pred))
        flags <- intersect(c("conv_all", "conv_sub", "conv_doublet", "converged"), names(info))
        for (sid in rownames(info)) {
            if ("spot_class" %in% names(info)) {
                calls[[sid]] <- list(class = as.character(info[sid, "spot_class"]),
                    first_type = as.character(info[sid, "first_type"]),
                    second_type = as.character(info[sid, "second_type"]))
            }
            if (length(flags)) convergence[[sid]] <- as.list(info[sid, flags, drop = FALSE])
        }
        totals <- colSums(w)
        valid <- totals > 0
        for (sid in colnames(w)[valid]) {
            native_sums[[sid]] <- unname(totals[sid])
            weights[[sid]] <- as.list(w[,sid] / unname(totals[sid]))
        }
        for (sid in setdiff(section_ids, colnames(w))) omitted[[sid]] <- "filtered_by_RCTD"
        for (sid in colnames(w)[!valid]) omitted[[sid]] <- "rejected_by_RCTD"
    }
    result <- list(weights = weights, doublet_calls = calls, diagnostics = list(spacexr = version("spacexr"),
        mode = config$rctd_mode, weight_scale = "proportion",
        normalization = "native weight divided by sum of native weights per spot",
        convergence = convergence, convergence_reported = length(convergence) > 0,
        native_weight_sums = native_sums, omitted_spots = omitted))
} else if (config$method == "giotto") {
    stopifnot(requireNamespace("GiottoClass", quietly = TRUE))
    instructions <- GiottoClass::createGiottoInstructions(python_path = Sys.which("python3"),
        show_plot = FALSE, save_plot = FALSE, return_plot = FALSE, no_python_warn = TRUE)
    dir.create(config$output_dir, recursive = TRUE, showWarnings = FALSE)
    exports <- list()
    for (section in unique(spots$section_id)) {
        idx <- which(spots$section_id == section)
        loc <- data.frame(sdimx = coords[idx,1], sdimy = coords[idx,2], cell_ID = ids[idx])
        giotto <- GiottoClass::createGiottoObject(expression = counts[,idx,drop=FALSE],
            spatial_locs = loc, instructions = instructions)
        path <- tempfile("giotto-section-", tmpdir = config$output_dir, fileext = ".rds")
        saveRDS(giotto, path)
        exports[[section]] <- path
    }
    result <- list(section_rds = exports, diagnostics = list(GiottoClass = version("GiottoClass")))
} else stop("unsupported R worker")
jsonlite::write_json(result, file.path(work, "result.json"), auto_unbox = TRUE,
                     digits = NA, null = "null", na = "null")
