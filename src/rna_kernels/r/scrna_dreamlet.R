# Mounted B1 driver. Each donor deletion reuses the full-cohort solver and design type.
run_b1 <- function(root, driver_dir, primary_only=FALSE) {
cfg <- jsonlite::fromJSON(file.path(root, "config.json"))
meta <- read.csv(file.path(root, "profiles.csv"), stringsAsFactors=FALSE)
meta$donor <- factor(meta$donor)
for (v in grep("^cat", names(meta), value=TRUE)) meta[[v]] <- factor(meta[[v]])
meta$profile <- sprintf("s%07d", seq_len(nrow(meta)))
rownames(meta) <- meta$profile
genes <- sprintf("g%07d", seq_len(cfg$genes))
matrix_input <- function(file, n) {
    x <- readBin(file.path(root,file), "double", n=cfg$genes*n, endian="little")
    stopifnot(length(x)==cfg$genes*n)
    matrix(x, nrow=cfg$genes, dimnames=list(genes,NULL))
}
counts <- matrix_input("profiles.bin", cfg$profiles)
colnames(counts) <- meta$profile
cell_method <- cfg$method %in% c("nebula","lemur")
needed <- unique(c("edgeR","limma", if(cfg$method=="dreamlet") "dreamlet",
                   if(cell_method) cfg$method))
if (!all(vapply(needed, requireNamespace, logical(1), quietly=TRUE))) quit(status=42L)
stopifnot(packageVersion("edgeR") >= "4.0.0", packageVersion("edgeR") < "5.0.0")
if (cell_method) {
    source(file.path(driver_dir, "scrna_nebula_lemur.R"), local=TRUE)
    cells <- matrix_input("cells.bin", cfg$cells)
    colnames(cells) <- paste0("c",seq_len(ncol(cells)))
    membership <- readBin(file.path(root,"membership.bin"),"integer", n=cfg$cells,endian="little")
    if(cfg$method=="lemur") {
        set.seed(cfg$seed)
        holdout <- rep(FALSE,ncol(cells))
        valid <- which(colSums(cells)>0)
        profile_cells <- split(valid,membership[valid])
        if(any(lengths(profile_cells)<4L)) stop("Too few cells for a within-specimen held-out split")
        for(idx in profile_cells) holdout[sample(idx, floor(length(idx)/2))] <- TRUE
        latent_dim <- min(10L,cfg$genes-1L,min(lengths(profile_cells)%/%2L)-1L)
    }
}
blank <- function(status="filtered") {
    data.frame(gene=seq_along(genes), status=status, effect=NA_real_, se=NA_real_,
               lower=NA_real_, upper=NA_real_, p_value=NA_real_)
}
fixed_formula <- function(solver) {
    terms <- c("arm", unlist(cfg$covariates),
        if (cfg$design=="paired_fixed" && solver!="nebula") "donor")
    reformulate(terms)
}
moderated <- function(fit) {
    coef <- match("arm", colnames(fit$coefficients))
    tab <- if (inherits(fit,"MArrayLM2")) {
        variancePartition::topTable(fit,coef=coef,number=Inf,sort.by="none",confint=TRUE)
    } else {
        limma::topTable(fit,coef=coef,number=Inf,sort.by="none",confint=TRUE)
    }
    se <- fit$stdev.unscaled[rownames(tab),coef] * sqrt(fit$s2.post[match(rownames(tab),rownames(fit$coefficients))])
    data.frame(effect=tab$logFC, se=se, lower=tab$CI.L, upper=tab$CI.R,
               p_value=tab$P.Value, row.names=rownames(tab))
}
dreamlet_fit <- function(x,d) {
    form <- fixed_formula("dreamlet")
    if(cfg$design=="mixed") form <- reformulate(c("arm",unlist(cfg$covariates),"(1|donor)"))
    # Construct the package's public pseudobulk container using one already-summed
    # column per profile. Restore the actual cell multiplicities for precision weights.
    sce <- SingleCellExperiment::SingleCellExperiment(assays=list(counts=x),
        colData=S4Vectors::DataFrame(profile=d$profile, population="pop", row.names=d$profile))
    pb <- dreamlet::aggregateToPseudoBulk(sce,sample_id="profile",cluster_id="population",verbose=FALSE)
    n <- SingleCellExperiment::int_colData(pb)$n_cells
    for (k in names(n)) n[[k]][] <- d[k,"cell_count"]
    SingleCellExperiment::int_colData(pb)$n_cells <- n
    SummarizedExperiment::colData(pb) <- S4Vectors::DataFrame(d[colnames(pb),,drop=FALSE])
    pre <- dreamlet::processAssays(pb,form,min.cells=1,min.count=0,min.samples=1,min.prop=0,quiet=TRUE)
    fit <- dreamlet::dreamlet(pre,form,robust=TRUE,min.cells=1,quiet=TRUE)
    if(any(dreamlet::details(pre)$formDropsTerms) || any(dreamlet::details(fit)$formDropsTerms)) {
        stop("dreamlet dropped a frozen design term")
    }
    moderated(fit[["pop"]])
}
edger_fit <- function(y,design,trend) {
    fit <- edgeR::glmQLFit(y,design,legacy=FALSE,robust=TRUE,abundance.trend=trend,dispersion=NULL,prior.count=0)
    tested <- edgeR::glmQLFTest(fit,coef="arm")
    j <- match("arm",colnames(design))
    # Local quasi-likelihood covariance from NB Fisher information and the
    # fitted posterior quasi-dispersion. Report the QL F-test p separately.
    dispersion <- rep_len(as.numeric(fit$dispersion),nrow(y))
    se <- vapply(seq_len(nrow(y)),function(i) {
        mu <- fit$fitted.values[i,]
        weights <- mu / (1+dispersion[i]*mu)
        covariance <- tryCatch(chol2inv(chol(crossprod(design,weights*design))),
                               error=function(e) NULL)
        if(is.null(covariance)) return(NA_real_)
        sqrt(fit$s2.post[i]*covariance[j,j]) / log(2)
    }, numeric(1))
    effect <- fit$coefficients[,j] / log(2)
    crit <- qt(.975,tested$df.total)
    out <- data.frame(effect=effect,se=se,lower=effect-crit*se,upper=effect+crit*se,
                      p_value=tested$table$PValue,row.names=rownames(y))
    if(!is.null(fit$failed)) out[fit$failed %in% TRUE,] <- NA_real_
    out
}
fit_one <- function(solver, omitted) {
    if(omitted %in% cfg$unsupported_pair_deletions) {
        stop("fewer_than_three_complete_population_pairs_after_donor_deletion")
    }
    set.seed(cfg$seed)
    d <- droplevels(meta[meta$profile_status=="observed" & as.character(meta$donor)!=as.character(omitted),,drop=FALSE])
    if(min(colSums(table(d$donor,factor(d$arm,levels=0:1))>0)) < 3) stop("insufficient biological replication")
    form <- fixed_formula(solver)
    design <- model.matrix(form, d)
    if(qr(design)$rank != ncol(design) || nrow(design)<=ncol(design) || kappa(design,exact=TRUE)>1000)
        stop("non-estimable or confounded frozen design")
    x <- counts[,d$profile,drop=FALSE]
    y <- edgeR::normLibSizes(edgeR::DGEList(x),method="TMM")
    keep <- edgeR::filterByExpr(y,design=design)
    out <- blank()
    if(!any(keep)) return(out)
    out$status[keep] <- "failed"
    y <- y[keep,,keep.lib.sizes=TRUE]
    result <- switch(solver,
        dreamlet=dreamlet_fit(x[keep,,drop=FALSE],d),
        edger_v4=edger_fit(y,design,nrow(y)>=500L),
        limma_voom=moderated(limma::eBayes(limma::lmFit(limma::voom(y,design,plot=FALSE),design),robust=TRUE)),
        limma_voom_qw=moderated(limma::eBayes(limma::lmFit(limma::voomWithQualityWeights(y,design,plot=FALSE),design),robust=TRUE)),
        nebula=cell_fit(solver,d,keep,form),
        lemur=cell_fit(solver,d,keep,form),
        rank_permutation=rank_fit(y,design),
        stop("unsupported frozen fit"))
    ix <- match(rownames(result),genes)
    if(anyNA(ix) || anyDuplicated(ix)) stop("misaligned gene table")
    enough <- is.finite(result$effect) & is.finite(result$p_value)
    if(solver!="lemur") enough <- enough & is.finite(result$lower) & is.finite(result$upper) & is.finite(result$se)
    out[ix[enough],names(result)] <- result[enough,,drop=FALSE]
    out$status[ix[enough]] <- "estimated"
    out
}
# Freedman-Lane permutation of residuals of normalized expression ranks for
# independent donors. The same schedule is reused across the measured family.
rank_fit <- function(y,design) {
    ranks <- t(apply(edgeR::cpm(y,log=TRUE),1,rank))
    X0 <- design[,colnames(design)!="arm",drop=FALSE]
    target <- qr.resid(qr(X0), design[,"arm"])
    residuals <- t(qr.resid(qr(X0),t(ranks)))
    score <- drop(residuals %*% target)
    exceed <- numeric(length(score))
    for(i in seq_len(999L)) exceed <- exceed + (abs(drop(residuals[,sample.int(ncol(ranks))] %*% target)) >= abs(score)-1e-10)
    effect <- score/sum(target^2)
    se <- sqrt(rowSums(t(qr.resid(qr(design),t(ranks)))^2)/(nrow(design)-ncol(design))/sum(target^2))
    width <- qt(.975,nrow(design)-ncol(design))*se
    data.frame(effect=effect,se=se,lower=effect-width,upper=effect+width,p_value=(exceed+1)/1000,row.names=rownames(y))
}
errors <- list()
run <- function(solver,id) {
    ans <- tryCatch(fit_one(solver,id),error=function(e) {
        if(id==0L) stop(e)
        errors[[as.character(id)]] <<- conditionMessage(e)
        blank("failed")
    })
    transform(ans, fit_id=as.integer(id), solver=solver)
}
outfile <- file.path(root,"fits.tsv")
options(digits=17)
solvers <- if(primary_only) cfg$method else c(cfg$method,cfg$sensitivity,if(cfg$rank_sensitivity) "rank_permutation")
for(solver in solvers) {
    ids <- if (!primary_only && solver==cfg$method) c(0L,as.integer(as.character(unique(meta$donor[meta$profile_status=="observed"])))) else 0L
    for(id in ids) {
        table <- run(solver,id)
        fresh <- !file.exists(outfile)
        write.table(table,outfile,append=!fresh,col.names=fresh,row.names=FALSE,sep="\t",quote=FALSE)
    }
}
interval <- switch(cfg$method,edger_v4="95% approximate posterior QL Fisher-information t interval",
    nebula="95% NB GLMM Wald interval",lemur="95% delete-one-donor jackknife t interval for the refitted neighborhood discovery pipeline",
    "95% empirical-Bayes moderated t interval")
jsonlite::write_json(list(versions=as.list(setNames(vapply(needed,function(p) as.character(packageVersion(p)),character(1)),needed)),
    interval=interval, design_rank=qr(model.matrix(fixed_formula(cfg$method),droplevels(meta[meta$profile_status=='observed',,drop=FALSE])))$rank, lodo_errors=errors,filter="filterByExpr",normalization="TMM for pseudobulk",
    gene_family="eligible tests including failures as p=1 for BH"),file.path(root,"diagnostics.json"),auto_unbox=TRUE)
}

if (sys.nframe()==0L) {
    driver_dir <- dirname(sub("^--file=", "", grep("^--file=",commandArgs(),value=TRUE)[1L]))
    run_b1(commandArgs(trailingOnly=TRUE)[[1L]], driver_dir)
}
