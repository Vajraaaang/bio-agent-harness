args <- commandArgs(trailingOnly = TRUE)
stopifnot(length(args) == 5L)
suppressPackageStartupMessages(library(bambu))
annotation <- bambu::prepareAnnotations(args[[3]])
fit <- bambu::bambu(reads = args[[1]], genome = args[[2]], annotations = annotation,
                    ncore = as.integer(args[[4]]))
bambu::writeBambuOutput(fit, path = args[[5]])
