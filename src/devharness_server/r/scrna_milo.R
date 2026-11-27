# ADR-26 canonical DA. No expression matrix enters this driver.
required <- c("miloR", "edgeR", "arrow", "jsonlite")
if (!all(vapply(required, requireNamespace, logical(1), quietly=TRUE))) quit(status=42)
args <- commandArgs(trailingOnly=TRUE)
driver <- sub("^--file=", "", grep("^--file=", commandArgs(FALSE), value=TRUE)[1])
if (!exists("milo_sce", mode="function")) source(file.path(dirname(driver), "scrna_milo_common.R"))

fit_milo_da <- function(input) {
    cfg <- input$cfg
    p <- cfg$parameters
    set.seed(p$seed)
    milo <- miloR::buildGraph(miloR::Milo(milo_sce(input)), k=p$k, d=p$d, reduced.dim="PCA")
    milo <- miloR::makeNhoods(milo, k=p$k, d=p$d, prop=p$prop, refined=TRUE, reduced_dims="PCA")
    milo <- miloR::countCells(milo, samples="sample", meta.data=as.data.frame(SummarizedExperiment::colData(milo)))
    if (p$fdr_weighting == "k-distance") milo <- miloR::calcNhoodDistance(milo, d=p$d, reduced.dim="PCA")
    samples <- colnames(miloR::nhoodCounts(milo))
    design <- input$design[samples,,drop=FALSE]
    fixed <- as.character(cfg$fixed)
    random <- as.character(cfg$random)
    formula <- reformulate(c(fixed, if (length(random)) sprintf("(1 | %s)", random)))
    fixed_matrix <- model.matrix(reformulate(fixed), design)
    stopifnot(qr(fixed_matrix)$rank == ncol(fixed_matrix), nrow(design) > ncol(fixed_matrix))
    exposure <- table(factor(input$design$sample[input$ids], levels=samples))
    result <- miloR::testNhoods(milo, design=formula, design.df=design,
        cell.sizes=as.numeric(exposure), robust=TRUE, norm.method="TMM", fdr.weighting=p$fdr_weighting,
        glmm.solver=if(length(random)) p$glmm_solver else NULL)
    result <- result[order(result$Nhood),,drop=FALSE]
    centers <- as.integer(unlist(miloR::nhoodIndex(milo)))
    stopifnot(identical(as.integer(result$Nhood), seq_along(centers)))
    rows <- data.frame(neighborhood=result$Nhood, center_index=centers,
        n_cells=as.integer(Matrix::colSums(miloR::nhoods(milo))), effect=result$logFC,
        p_value=result$PValue, spatial_fdr=result$SpatialFDR)
    rows$missing_reason <- NA_character_
    if (length(random)) {
        vars <- grep("_variance$", names(result), value=TRUE)
        if (!length(vars)) stop("Native GLMM returned no variance components")
        rows$converged <- as.logical(result$Converged)
        rows$singular <- apply(result[vars], 1, function(v) any(v <= 1e-8))
        rows[vars] <- result[vars]
        rows$se <- result$SE
        rows$missing_reason[is.na(rows$singular) | rows$singular] <- "singular_or_missing_random_effect"
        rows$missing_reason[!rows$converged | is.na(rows$converged)] <- "GLMM_failed_to_converge"
    } else {
        rows$ql_f <- result$F
    }
    invalid <- !is.finite(rows$effect) | !is.finite(rows$p_value) | !is.finite(rows$spatial_fdr)
    rows$missing_reason[invalid & is.na(rows$missing_reason)] <- "native_test_nonfinite"
    failed <- !is.na(rows$missing_reason)
    if (any(failed)) {
        # Retain the entire prespecified graph family in the correction. Ineligible
        # fits contribute the conservative null p=1 and never receive a reportable test.
        all_p <- replace(rows$p_value, failed, 1)
        rows$spatial_fdr <- miloR::graphSpatialFDR(x.nhoods=miloR::nhoods(milo),
            graph=miloR::graph(milo), pvalues=all_p, k=p$k, weighting=p$fdr_weighting,
            reduced.dimensions=input$embedding, distances=miloR::nhoodDistances(milo),
            indices=miloR::nhoodIndex(milo))
        fields <- intersect(c("effect", "p_value", "spatial_fdr", "se", "ql_f"), names(rows))
        rows[failed,fields] <- NA_real_
    }
    rows$q_value <- p.adjust(rows$p_value, "BH", n=nrow(rows))
    list(rows=rows, n_nhoods=nrow(rows), package_versions=milo_package_versions(),
         normalization="TMM", exposure="retained_cells_per_specimen",
         native_effect_scale=if(length(random)) "GLMM log link coefficient" else "log2_fold_change",
         test=if(length(random)) paste("native NB-GLMM", p$glmm_solver) else "robust edgeR QL F-test")
}

# The offline calibration runner sources this driver to reuse exactly the fitted procedure.
if (sys.nframe() == 0L) {
    fit <- capture_milo_warnings(fit_milo_da(load_milo_input(args[1])))
    write_milo_fit(fit, args[1])
}
