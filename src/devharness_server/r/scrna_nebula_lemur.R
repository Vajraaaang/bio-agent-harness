# One frozen cell-level model. The caller repeats this fit with whole donors removed.
cell_fit <- function(solver,d,keep,form) {
    pick <- which(meta$profile[membership] %in% d$profile & colSums(cells)>0)
    pick <- pick[order(meta$donor[membership[pick]])]
    md <- droplevels(meta[membership[pick],,drop=FALSE])
    rownames(md) <- colnames(cells)[pick]
    libraries <- colSums(cells[,pick,drop=FALSE])
    x <- Matrix::Matrix(cells[keep,pick,drop=FALSE],sparse=TRUE)
    if(solver=="nebula") {
        fit <- nebula::nebula(x,id=as.integer(md$donor),pred=model.matrix(form,md),
                              offset=libraries,method="HL",ncore=1)
        tab <- fit$summary
        ok <- fit$convergence > -20
        tab <- tab[ok,,drop=FALSE]
        effect <- tab$logFC_arm / log(2)
        se <- tab$se_arm / log(2)
        return(data.frame(effect=effect,se=se,lower=effect-qnorm(.975)*se,upper=effect+qnorm(.975)*se,
                          p_value=tab$p_arm,row.names=as.character(tab$gene)))
    }
    # Infer the latent DE neighborhoods on training cells, then use held-out
    # counts from separate cells for donor-level pseudobulk testing in LEMUR.
    logcounts <- log1p(x %*% Matrix::Diagonal(x=median(libraries)/libraries)) / log(2)
    dimnames(logcounts) <- dimnames(x)
    sce <- SingleCellExperiment::SingleCellExperiment(assays=list(counts=x,logcounts=logcounts),
        colData=S4Vectors::DataFrame(md))
    fit <- lemur::lemur(sce,design=form,n_embedding=min(latent_dim,nrow(x)-1L),
                        test_fraction=holdout[pick],verbose=FALSE)
    fit <- lemur::test_de(fit,contrast=cond(arm=1)-cond(arm=0))
    tab <- lemur::find_de_neighborhoods(fit,group_by=lemur::vars(donor,arm),test_method="edgeR",
                                        add_diff_in_diff=FALSE,verbose=FALSE)
    data.frame(effect=tab$lfc,se=NA_real_,lower=NA_real_,upper=NA_real_,p_value=tab$pval,
               row.names=tab$name)
}
