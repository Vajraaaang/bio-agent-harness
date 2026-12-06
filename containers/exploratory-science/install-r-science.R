# Install required CRAN & Bioconductor packages directly into /opt/exploratory/R.
lock <- jsonlite::fromJSON("/opt/exploratory/r-package-lock.json", simplifyVector = FALSE)
lib_dir <- "/opt/exploratory/R"
dir.create(lib_dir, recursive = TRUE, showWarnings = FALSE)
.libPaths(c(lib_dir, .libPaths()))

if (!requireNamespace("BiocManager", quietly = TRUE)) {
  install.packages("BiocManager", lib = lib_dir, repos = "https://cloud.r-project.org")
}
pkgs <- unique(c(names(lock$required_packages), "jsonlite", "Matrix", "speckle"))
missing <- pkgs[!vapply(pkgs, function(p) requireNamespace(p, quietly = TRUE), logical(1L))]
if (length(missing) > 0L) {
  BiocManager::install(
    missing,
    lib = lib_dir,
    update = FALSE,
    ask = FALSE,
    Ncpus = 2L
  )
}
for (p in pkgs) {
  if (!requireNamespace(p, quietly = TRUE)) {
    stop("Failed to install required R package: ", p)
  }
}
