# Install SHA-256 verified R/Bioconductor packages strictly from r-package-lock.json.
lock <- jsonlite::fromJSON("/opt/exploratory/r-package-lock.json", simplifyVector = FALSE)
lib_dir <- "/opt/exploratory/R"
dir.create(lib_dir, recursive = TRUE, showWarnings = FALSE)
.libPaths(c(lib_dir, .libPaths()))

dl_dir <- tempfile("r_locked_pkgs_")
dir.create(dl_dir, recursive = TRUE, showWarnings = FALSE)
on.exit(unlink(dl_dir, recursive = TRUE, force = TRUE), add = TRUE)

for (entry in lock$r_packages) {
  pkg <- entry$package
  ver <- entry$version
  if (requireNamespace(pkg, quietly = TRUE) && as.character(packageVersion(pkg)) == ver) {
    next
  }
  dest <- file.path(dl_dir, basename(entry$file))
  status <- utils::download.file(entry$url, destfile = dest, mode = "wb", quiet = TRUE)
  if (!identical(status, 0L) || !file.exists(dest)) {
    stop("Failed to download locked R package ", pkg, " from ", entry$url)
  }
  out <- system2("sha256sum", args = shQuote(dest), stdout = TRUE)
  actual <- sub("\\s.*$", "", trimws(out[[1L]]))
  if (!identical(tolower(actual), tolower(entry$sha256))) {
    stop("SHA-256 mismatch for ", pkg, ": expected ", entry$sha256, ", got ", actual)
  }
  install.packages(dest, lib = lib_dir, repos = NULL, quiet = TRUE)
}

for (p in names(lock$required_packages)) {
  if (!requireNamespace(p, quietly = TRUE)) {
    stop("Failed to install required R package: ", p)
  }
}
