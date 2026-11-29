# One independent biological study per job. No pooling across benchmark studies.
options(warn=1)
.libPaths(c("/opt/rna/m4-R", .libPaths()))
engine <- commandArgs(trailingOnly=TRUE)[1]
package <- switch(engine, satuRn="satuRn", DRIMSeq="DRIMSeq", edgeR_diffSplice="edgeR",
                  stop("unknown_engine"))
locked <- c(satuRn="1.20.0", DRIMSeq="1.40.0", edgeR="4.10.7", stageR="1.34.0")
versions <- vapply(names(locked), function(p) as.character(packageVersion(p)), character(1))
stopifnot(all(versions == locked))
jobs <- jsonlite::fromJSON(file("stdin"), simplifyVector=FALSE)
matrix_rows <- function(x) do.call(rbind, lapply(x, unlist, use.names=FALSE))
run <- function(job) {
  set.seed(337)
  y <- t(matrix_rows(job$counts))
  design <- matrix_rows(job$design)
  colnames(design) <- paste0("x", seq_len(ncol(design)))
  tx <- paste0("t", seq_len(nrow(y)))
  gene <- paste0("g", unlist(job$parents))
  ids <- unique(gene)
  units <- paste0("u", seq_len(ncol(y)))
  dimnames(y) <- list(tx, units)
  map <- data.frame(tx=tx, gene=gene)
  p <- setNames(rep(NA_real_, length(tx)), tx)
  gp <- setNames(rep(NA_real_, length(ids)), ids)
  if (engine == "DRIMSeq") {
    counts <- data.frame(gene_id=gene, feature_id=tx, y, check.names=FALSE)
    d <- DRIMSeq::dmDSdata(counts=counts, samples=data.frame(sample_id=units))
    d <- DRIMSeq::dmPrecision(d, design=design, verbose=FALSE)
    d <- DRIMSeq::dmFit(d, design=design, verbose=FALSE)
    d <- DRIMSeq::dmTest(d, coef=2, verbose=FALSE)
    tab <- DRIMSeq::results(d, level="feature")
    p[tab$feature_id] <- tab$pvalue
    parent <- DRIMSeq::results(d, level="gene")
    gp[parent$gene_id] <- parent$pvalue
  } else if (engine == "edgeR_diffSplice") {
    d <- edgeR::DGEList(counts=y, genes=data.frame(gene=gene, tx=tx))
    d <- edgeR::calcNormFactors(d)
    d <- edgeR::estimateDisp(d, design, robust=TRUE)
    fit <- edgeR::glmQLFit(d, design, robust=TRUE)
    res <- limma::diffSplice(fit, geneid="gene", exonid="tx", coef=2, verbose=FALSE)
    p[as.character(res$genes$tx)] <- as.numeric(res$p.value)
    gp[as.character(res$gene.genes$gene)] <- as.numeric(res$gene.F.p.value)
  } else {
    rd <- S4Vectors::DataFrame(gene_id=gene, isoform_id=tx, row.names=tx)
    cd <- S4Vectors::DataFrame(design, row.names=units)
    s <- SummarizedExperiment::SummarizedExperiment(
      assays=list(counts=y), colData=cd, rowData=rd)
    form <- reformulate(colnames(design), intercept=FALSE)
    s <- satuRn::fitDTU(s, formula=form, parallel=FALSE, verbose=FALSE)
    contrast <- matrix(as.numeric(seq_len(ncol(design)) == 2L), ncol=1,
                       dimnames=list(colnames(design), "condition"))
    s <- satuRn::testDTU(s, contrast, diagplot1=FALSE, diagplot2=FALSE, sort=FALSE)
    # Prospectively use the model's raw test across all cohort sizes.
    p[] <- SummarizedExperiment::rowData(s)$fitDTUResult_condition$pval
    gp[] <- vapply(ids, function(g) {
      v <- p[gene == g]
      if (all(is.na(v))) return(NA_real_)
      min(1, min(v, na.rm=TRUE) * if (length(v) == 2) 1 else length(v))
    }, numeric(1))
  }
  valid <- function(x) all(is.na(x) | (is.finite(x) & x >= 0 & x <= 1))
  stopifnot(valid(p), valid(gp))
  # ADR-32 keeps every eligible failed hypothesis in the screening/confirmation
  # denominator. The padded values are never returned as measured estimates.
  pad <- function(x) { x[is.na(x)] <- 1; x }
  gq <- p.adjust(pad(gp), method="BH")
  q <- rep(NA_real_, length(p))
  if (any(gq <= job$alpha)) {
    sr <- stageR::stageRTx(pScreen=pad(gp),
      pConfirmation=matrix(pad(p), ncol=1, dimnames=list(tx, "transcript")),
      pScreenAdjusted=FALSE, tx2gene=map)
    sr <- stageR::stageWiseAdjustment(sr, method="dtu", alpha=job$alpha)
    tab <- stageR::getAdjustedPValues(sr, order=FALSE, onlySignificantGenes=FALSE)
    q <- as.numeric(tab$transcript[match(tx, tab$txID)])
    q <- pmax(q, p, unname(gq[gene]))
    q[gq[gene] > job$alpha | is.na(gp[gene]) | is.na(p)] <- NA_real_
  }
  gq[is.na(gp)] <- NA_real_
  list(gene_p=unname(gp), gene_q=unname(gq), tx_p=unname(p), tx_q=unname(q))

}
sink(stderr())
results <- lapply(jobs, function(j) tryCatch(run(j), error=function(e)
    list(error=conditionMessage(e))))
sink()
cat(jsonlite::toJSON(list(results=results, package_versions=as.list(versions),
    arch=R.version$arch, r_version=R.version.string), digits=17, na="null"))
