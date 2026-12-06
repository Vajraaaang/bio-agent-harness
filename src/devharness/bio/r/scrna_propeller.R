args <- commandArgs(trailingOnly=TRUE)
if (!requireNamespace("speckle", quietly=TRUE)) quit(status=42)
counts <- t(as.matrix(read.table(file.path(args[1], "counts"), header=FALSE)))
design <- as.matrix(read.table(file.path(args[1], "design"), header=FALSE))
rownames(counts) <- paste0("type_", seq_len(nrow(counts)))
proportions <- sweep(counts, 2, colSums(counts), "/")
# Algebraically identical to speckle::getTransformedProps on the expanded labels.
if (args[2] == "asin") {
    transformed <- asin(sqrt(proportions))
} else {
    adjusted <- counts + 0.5
    transformed <- qlogis(sweep(adjusted, 2, colSums(adjusted), "/"))
}
props <- list(Counts=counts, Proportions=proportions, TransformedProps=transformed)
contrast <- c(-1, 1, rep(0, ncol(design) - 2))
robust <- nrow(counts) > 2
tested <- speckle::propeller.ttest(props, design, contrast, robust=robust, trend=FALSE, sort=FALSE)
# Extract the matching transformed-scale coefficient and moderated interval. Speckle
# returns a raw proportion ratio alongside its transformed-scale t-test.
fit <- limma::contrasts.fit(limma::lmFit(transformed, design), contrast)
fit <- limma::eBayes(fit, robust=robust, trend=FALSE)
stopifnot(isTRUE(all.equal(unname(tested$P.Value), unname(as.numeric(fit$p.value)))))
effect <- as.numeric(fit$coefficients)
se <- as.numeric(fit$stdev.unscaled) * sqrt(fit$s2.post)
margin <- qt(0.975, fit$df.total) * se
rows <- data.frame(effect=effect, lower=effect-margin, upper=effect+margin,
                   p_value=tested$P.Value, q_value=tested$FDR)
stopifnot(all(is.finite(as.matrix(rows))))
out <- list(effects=rows, package_versions=list(speckle=as.character(packageVersion("speckle")),
                                                limma=as.character(packageVersion("limma"))))
jsonlite::write_json(out, file.path(args[1], "fit.json"), digits=NA, auto_unbox=TRUE)
