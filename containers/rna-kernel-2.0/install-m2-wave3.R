lock <- jsonlite::fromJSON("/opt/rna/r-m2-wave3-sources.lock.json")
paths <- file.path("/packages", lock$file)
actual <- sub(" .*", "", system2("sha256sum", paths, stdout = TRUE))
stopifnot(identical(actual, lock$sha256))
for (i in seq_len(nrow(lock))) {
    status <- system2(file.path(R.home("bin"), "R"),
                      c("CMD", "INSTALL", "--no-multiarch", "--no-docs",
                        "--no-help", "--no-html", "--no-test-load",
                        "--library=/opt/rna/m2-wave3-R", paths[i]))
    stopifnot(status == 0L,
              as.character(packageVersion(lock$package[i])) ==
                  as.character(package_version(lock$version[i])))
}
for (pkg in c("miloR", "miloDE", "dreamlet", "edgeR", "lemur", "nebula", "speckle", "arrow"))
    stopifnot(requireNamespace(pkg, quietly = FALSE))
