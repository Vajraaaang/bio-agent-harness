# Independent whole-study draws; same graph, design and fitting function as the mounted route.
options(warn=1)
args <- commandArgs(trailingOnly=TRUE)
driver_dir <- args[1]
# The source file finds its shared helpers relative to the invoked entry point.
source(file.path(driver_dir, "scrna_milo_common.R"))
env <- new.env(parent=globalenv())
sys.source(file.path(driver_dir, "scrna_milo.R"), envir=env)
stratum <- match.arg(args[2], c("independent", "paired", "repeated"))
first <- as.integer(args[3])
last <- as.integer(args[4])
out <- args[5]
stopifnot(first >= 1L, last >= first, last <= 1350L)
g <- function(study) {
    set.seed(730000 + study + 2000L * match(stratum, c("independent", "paired", "repeated")))
    n <- switch(stratum, independent=12L, paired=16L, repeated=68L)
    groups <- rep(c("A", "B"), n/2)
    donors <- switch(stratum, independent=seq_len(n), paired=rep(seq_len(n/2), each=2),
        repeated=c(rep(seq_len(32),each=2), 1:4))
    design <- data.frame(sample=paste0("s", seq_len(n)), donor=factor(donors),
        condition=factor(groups, levels=c("A", "B")))
    rownames(design) <- design$sample
    # Vary capture depth and biological composition at the donor level independently of condition.
    depth <- sample(30:50, n, replace=TRUE)
    ids <- rep(seq_len(n), depth)
    shifts <- rnorm(max(donors), sd=0.18)
    embedding <- matrix(rnorm(length(ids)*3), ncol=3)
    embedding[,1] <- embedding[,1] + shifts[donors[ids]]
    fixed <- switch(stratum, paired=c("donor","condition"), "condition")
    random <- if(stratum == "repeated") "donor" else character()
    cfg <- list(parameters=list(k=15L, d=3L, prop=if(stratum=="repeated") 0.008 else 0.05,
        reference="A", test="B", fdr_weighting="graph-overlap", seed=123L, glmm_solver="HE-NNLS"),
        fixed=fixed, random=random, n_cells=length(ids))
    result <- env$fit_milo_da(list(embedding=embedding, ids=ids, design=design, cfg=cfg))
    rows <- result$rows
    if (!all(is.finite(rows$spatial_fdr))) stop("Non-estimable neighborhoods")
    data.frame(study=study, neighborhoods=nrow(rows), any_discovery=any(rows$spatial_fdr <= 0.05), failed=FALSE)
}
for (i in first:last) {
    row <- tryCatch(g(i), error=function(e) {
        message("Study ", i, " failed: ", conditionMessage(e))
        data.frame(study=i, neighborhoods=NA_integer_, any_discovery=NA, failed=TRUE)
    })
    write.table(row, out, col.names=!file.exists(out), row.names=FALSE, append=file.exists(out), sep=",", quote=FALSE)
}
