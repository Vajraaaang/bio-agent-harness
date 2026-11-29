# Bioconductor 3.23, immutable source archive from its public repository.
pkg <- "/packages/DRIMSeq_1.40.0.tar.gz"
expected <- "827899b337d12e353cf59b2f7f1e76b511b857fe695f723d0dcc371516e1df26"
stopifnot(strsplit(system2("sha256sum", pkg, stdout=TRUE), " ")[[1]][1] == expected)
lib <- "/opt/rna/m4-R"
dir.create(lib, recursive=TRUE, showWarnings=FALSE)
.libPaths(c(lib, .libPaths()))
install.packages(pkg, lib=lib, repos=NULL, type="source")
locked <- c(DRIMSeq="1.40.0", satuRn="1.20.0", edgeR="4.10.7", stageR="1.34.0")
for (p in names(locked)) stopifnot(as.character(packageVersion(p)) == locked[[p]])
