# Fixed MultiNicheNet driver: retains BOTH upregulated and downregulated interactions.
args <- commandArgs(trailingOnly = TRUE)
stopifnot(length(args) == 3L)
required <- c("multinichenetr", "SingleCellExperiment", "scuttle", "Matrix", "jsonlite")
if (!all(vapply(required, requireNamespace, logical(1), quietly = TRUE))) quit(status = 42L)
setwd(args[[1]])
set.seed(as.integer(args[[3]]))
counts <- methods::as(Matrix::readMM("counts.mtx"), "CsparseMatrix")
rownames(counts) <- jsonlite::fromJSON("genes.json")
colnames(counts) <- paste0("C", seq_len(ncol(counts)))
meta <- read.csv("metadata.csv", stringsAsFactors = TRUE)
rownames(meta) <- colnames(counts)
sce <- SingleCellExperiment::SingleCellExperiment(
    assays = list(counts = counts), colData = S4Vectors::DataFrame(meta))
sce <- scuttle::logNormCounts(sce)
lr <- read.csv("lr.csv", stringsAsFactors = FALSE)
targets <- read.csv("targets.csv", stringsAsFactors = FALSE)
prior <- matrix(0, nrow = length(unique(targets$target)), ncol = length(unique(targets$ligand)),
                dimnames = list(unique(targets$target), unique(targets$ligand)))
prior[cbind(match(targets$target, rownames(prior)), match(targets$ligand, colnames(prior)))] <- targets$weight
fit <- multinichenetr::multi_nichenet_analysis(
    sce = sce, celltype_id = "cell_type", sample_id = "donor", group_id = "condition",
    batches = NA, covariates = NA, lr_network = lr, ligand_target_matrix = prior,
    contrasts_oi = "'Target-Baseline','Baseline-Target'",
    contrast_tbl = tibble::tibble(contrast = c("Target-Baseline", "Baseline-Target"), group = c("Target", "Baseline")),
    min_cells = as.double(args[[2]]), min_sample_prop = 0.5, de_method_oi = "edgeR",
    p_val_adj = TRUE, empirical_pval = FALSE, n.cores = 1)
priority <- as.data.frame(fit$prioritization_tables$group_prioritization_tbl)
activity <- as.data.frame(fit$ligand_activities_targets_DEgenes$ligand_activities)
priority <- unique(priority[, c("group", "sender", "receiver", "ligand", "receptor", "prioritization_score")])
# Retain both Target ("up") and Baseline ("down") contrasts matched cleanly to their group.
activity <- unique(activity[activity$contrast %in% c("Target-Baseline", "Baseline-Target"),
                            c("contrast", "direction_regulation", "receiver", "ligand", "target", "activity", "ligand_target_weight")])
activity$group <- ifelse(activity$contrast == "Target-Baseline", "Target", "Baseline")
combined <- merge(priority, activity, by = c("group", "receiver", "ligand"))
combined <- combined[complete.cases(combined), ]
names(combined)[match(c("prioritization_score", "activity", "ligand_target_weight"), names(combined))] <-
    c("score", "receiver_activity", "target_weight")
combined <- combined[order(-combined$score, combined$sender, combined$receiver, combined$ligand,
                           combined$receptor, combined$target), ]
jsonlite::write_json(list(rows = combined, bidirectional = TRUE,
                          package_version = as.character(utils::packageVersion("multinichenetr"))),
                     "fit.json", dataframe = "rows", auto_unbox = TRUE, digits = NA)
