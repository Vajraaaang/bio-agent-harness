# Software staged separately from scientific execution. All network IO is disabled
# by the Dockerfile. Source order resolves the transitive delta from Wave 1.
# Banksy 1.9.6 upstream SHA 70175fbfe10d5ee38efeaba86575bc55965c1ed3
# supplies lazy, group-aware PCA. The 3.23 release predates that interface.
# SPARK upstream SHA a8b4bf27b804604dfda53da42992f100b8e4e727.
# Remaining archives are from CRAN and Bioconductor 3.23.
sources <- c(
    "aricode_1.1.0.tar.gz" = "9a68d846fd14edb62fc90073083b547f5c8442f0d332fbda654cf9a03b0746f4",
    "dbscan_1.3.0.tar.gz" = "aa6d949390fecb6aea231683c50318d7e48f15306888ad2afb156d25f0775808",
    "magick_2.9.1.tar.gz" = "26ac6072279def657f7fef2875b23cff330dc1ab22a410f10daea56ed425219d",
    "SpatialExperiment_1.22.0.tar.gz" = "a57f4be93e48d6345c14332a3aded3cdd5ecd8c37c59b7f8a534fd63587432b3",
    "mclust_6.1.4.tar.gz" = "e65b518e31421071c806230849be570ee8e7263ead6fddc9845ee3db1f805217",
    "pROC_1.19.1.tar.gz" = "cb1849e8e55c43e15072646757c9c12e3fe7f9b662dd3ff769a7c87bdd32e65c",
    "sccore_1.0.8.tar.gz" = "ad0675ae5eb0a743b43e9a782106013cf8253010b541a6a611a91a87bdf78a6b",
    "leidenAlg_1.1.8.tar.gz" = "9d2b51ac292abaf18fb0c95a5cac48659839ec2ef863378509ed04a917c06c08",
    "RcppHungarian_0.3.tar.gz" = "2ab052c0deb9e4d4352a2ed2e595813eaa36bdea0b567b836e1c5aa9ce899d03",
    "UCSC.utils_1.8.0.tar.gz" = "1e215d70540880793065b90d513ee37ef44a29983802e4487eb5d8b6851b8a8a",
    "GenomeInfoDb_1.48.0.tar.gz" = "42a1f6912a7c3972234004b88599b2af03553ed22a6566915094dbd6371be983",
    "Banksy-70175fb.tar.gz" = "d5443b4921123aee11fd24507a87e04ee6db84d478b604f8fca9f68b5587f6ac",
    "harmony_2.0.5.tar.gz" = "907a3c4808656f6bad5a8e314704f92a0cb159ae298390315d5c73794d9a0c6c",
    "quadprog_1.5-8.tar.gz" = "22128dd6b08d3516c44ff89276719ad4fe46b36b23fdd585274fa3a93e7a49cd",
    "yulab.utils_0.2.7.tar.gz" = "afb9d7e134bba9bebe5e359b2ed3474003f7dd9087c39e8d93031265b24d75f3",
    "ggfun_0.2.2.tar.gz" = "46cc6162ff9683d9d43e495b7f145231e35a7af1602b45884ab7da045e823385",
    "scatterpie_0.2.6.tar.gz" = "bbb93441b98dc8c2af0131c1ed578be4b89563c12e14a7643c411e82a018d994",
    "spacexr_1.4.0.tar.gz" = "52a60eafd73e1c9180b4afb1097ad85f0cb3e6a151bf7f190f383b277baa8f33",
    "rdist_0.0.6.tar.gz" = "a9a440ecd2ed6605ff7d20e5b5b2d24ecb818e43dabdbe3aa86da459a9a13fb5",
    "BRISC_1.0.6.tar.gz" = "59be51a6e50d2f784491f27058318d19ce74cc0899808cef2840c6e83a19b1de",
    "nnSVG_1.16.1.tar.gz" = "a970f8502bbc27db9cdb8b050f85d66593344b7ca7856af546487cf05d241f59",
    "CompQuadForm_1.4.4.tar.gz" = "84af2087bf7cd6dfb7aa9468fd88939267559f46c0dc7bea9d010314f42fa143",
    "matlab_1.0.4.1.tar.gz" = "fc3fba560b73a9bf0a4f317340856c91af2c9dcc80f5df291f3f7e6d6ac4fd50",
    "doParallel_1.0.17.tar.gz" = "b96a25ad105a654d70c7b4ca27290dc9967bc47f4668b2763927a886b178abd7",
    "SPARK_1.1.1.tar.gz" = "3823e69f444a2fb800e24eff726a92460dd28f878977686cb0ad5ae3bd3490b4"
)
lib <- "/build-R"
dir.create(lib, recursive = TRUE, showWarnings = FALSE)
.libPaths(c(lib, .libPaths()))
for (archive in names(sources)) {
    path <- file.path("/packages/r", archive)
    observed <- strsplit(system2("sha256sum", shQuote(path), stdout = TRUE), " ")[[1]][1]
    stopifnot(identical(observed, unname(sources[[archive]])))
    package <- sub("[-_].*", "", archive)
    marker <- file.path(lib, paste0(".", package, "-", observed))
    if (file.exists(marker) && requireNamespace(package, quietly = TRUE)) next
    if (package == "SPARK") {
        # Upstream includes prebuilt macOS objects. Always compile from source.
        dest <- tempfile()
        dir.create(dest)
        utils::untar(path, exdir = dest)
        path <- list.dirs(dest, recursive = FALSE)[[1L]]
        src <- file.path(path, "src")
        unlink(list.files(src, "\\.(o|so|dll)$", full.names = TRUE))
        makevars <- file.path(src, "Makevars")
        writeLines(sub("CXX_STD = CXX11", "CXX_STD = CXX17", readLines(makevars)), makevars)
    }
    if (system2("R", c("CMD", "INSTALL", "--preclean", "--no-multiarch", "-l", lib, path)) != 0L)
        stop("Install failed: ", archive)
    file.create(marker)
}
for (p in c("SPARK", "nnSVG", "Banksy", "spacexr", "harmony", "arrow"))
    stopifnot(requireNamespace(p, quietly = TRUE))
stopifnot("lazy" %in% names(formals(Banksy::runBanksyPCA)))
