# SCEPTRE uses raw gene and guide UMI counts. No caller-supplied test statistics.
suppressPackageStartupMessages(library(sceptre))
stopifnot(packageVersion("sceptre") >= "0.9.0")
args <- commandArgs(trailingOnly = TRUE)
stopifnot(length(args) == 1)
setwd(args[[1]])
params <- jsonlite::read_json("parameters.json", simplifyVector = TRUE)
set.seed(params$seed)
read_table <- function(file) {
    read.csv(file, colClasses = "character", check.names = FALSE, na.strings = character())
}
gi <- read_table("guides.csv")
pairs <- read_table("pairs.csv")
obs <- read_table("covariates.csv")
cells <- obs[[1]]
covs <- obs[-1]
for (k in names(covs)) {
    covs[[k]] <- if (startsWith(k, "cat")) factor(covs[[k]]) else as.numeric(covs[[k]])
}
genes <- read_table("genes.csv")$gene
umi <- as(Matrix::readMM("expression.mtx"), "CsparseMatrix")
guides <- as(Matrix::readMM("guides.mtx"), "CsparseMatrix")
dimnames(umi) <- list(genes, cells)
dimnames(guides) <- list(gi$grna_id, cells)
rownames(covs) <- cells
x <- import_data(umi, guides, gi, moi = params$moi, extra_covariates = covs)
formula <- reformulate(c("log(response_n_umis)", names(covs)))
design <- model.matrix(formula, get_cell_covariates(x))
if (qr(design)$rank != ncol(design)) stop("Non-estimable SCEPTRE covariate design")
x <- set_analysis_parameters(x, discovery_pairs = pairs, formula_object = formula,
                             control_group = if (params$moi == "low") "nt_cells" else "complement",
                             resampling_mechanism = "crt", side = "both")
x <- assign_grnas(x, method = "thresholding", threshold = params$guide_threshold,
                  print_progress = FALSE)
x <- run_qc(x)
assigned <- get_grna_assignments(x, apply_cellwise_qc = TRUE)
n_guides <- Matrix::colSums(assigned)
if (params$moi == "low" && any(n_guides > 1)) stop("Ambiguous guide assignments in low MOI")
n_ntc <- sum(gi$grna_target == "non-targeting")
cal <- NULL
if (n_ntc >= 2L) {
    # Downstream admission also rejects an undersized or duplicate pair family.
    x <- tryCatch(
        run_calibration_check(x, n_calibration_pairs = params$calibration_pairs,
                              calibration_group_size = 1L, print_progress = FALSE),
        error = function(e) {
            if (!grepl("No negative control pair passes", conditionMessage(e), fixed = TRUE)) stop(e)
            x
        }
    )
    if (nrow(x@calibration_result) > 0L) cal <- get_result(x, "run_calibration_check")
}
x <- run_discovery_analysis(x, print_progress = FALSE)
to_table <- function(d, role) {
    if (is.null(d) || !nrow(d)) return(NULL)
    data.frame(role = role, guide_target = d$grna_target, gene = d$response_id,
               pass_qc = d$pass_qc, effect = d$log_2_fold_change, p_value = d$p_value,
               n_nonzero_treated = d$n_nonzero_trt, n_nonzero_control = d$n_nonzero_cntrl)
}
out <- rbind(to_table(cal, "ntc"), to_table(get_result(x, "run_discovery_analysis"), "discovery"))
write.csv(out, "fit.csv", row.names = FALSE, na = "")
jsonlite::write_json(list(n_qc_cells = length(n_guides), n_assigned = sum(n_guides > 0),
                          n_multi_assigned = sum(n_guides > 1), package_version = as.character(packageVersion("sceptre"))),
                     "assignment.json", auto_unbox = TRUE)
