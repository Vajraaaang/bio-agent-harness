lock <- jsonlite::fromJSON("/opt/rna/r-m2-wave4-sources.lock.json")
paths <- file.path("/packages", lock$filename)
actual <- sub(" .*", "", system2("sha256sum", paths, stdout = TRUE))
stopifnot(identical(actual, lock$sha256))
lib <- "/opt/rna/m2-wave4-R"
dir.create(lib, recursive = TRUE, showWarnings = FALSE)
.libPaths(c(lib, .libPaths()))
# Build a local repository so R can schedule independent dependency branches.
repo <- tempfile("local-cran-")
contrib <- file.path(repo, "src/contrib")
dir.create(contrib, recursive = TRUE)
for (i in seq_along(paths)) {
    dest <- file.path(contrib, basename(paths[i]))
    if (startsWith(lock$url[i], "https://codeload.github.com/")) {
        # tools::write_PACKAGES needs a canonical package directory in each tar.
        temp <- tempfile("source-")
        dir.create(temp)
        untar(paths[i], exdir = temp)
        root <- list.dirs(temp, recursive = FALSE)
        stopifnot(length(root) == 1L, file.rename(root, file.path(temp, lock$package[i])))
        status <- system2("tar", c("-czf", dest, "-C", temp, lock$package[i]))
        stopifnot(status == 0L)
        unlink(temp, recursive = TRUE)
    } else {
        stopifnot(file.symlink(paths[i], dest))
    }
}
tools::write_PACKAGES(contrib, latestOnly = TRUE)
installed <- installed.packages(lib.loc = lib)
pending <- setdiff(lock$package, rownames(installed))
if (length(pending)) {
    install.packages(pending, repos = paste0("file://", repo), lib = lib,
                     type = "source", Ncpus = 4L, dependencies = NA,
                     INSTALL_opts = c("--no-docs", "--no-help", "--no-html", "--no-multiarch"))
}
for (i in seq_len(nrow(lock))) {
    stopifnot(as.character(packageVersion(lock$package[i], lib.loc = lib)) ==
              as.character(package_version(lock$version[i])))
}
for (p in c("tradeSeq", "condiments", "Lamian", "multinichenetr", "sceptre")) {
    stopifnot(requireNamespace(p, quietly = FALSE))
}
