# Build from the repository root. The base is a multi-architecture Python 3.13 index.
FROM python@sha256:cc55e4ded9c95f6ce2133b3d096db43f214d280c2a8af65d83e246c8fa7d168c
RUN apt-get update && apt-get install -y --no-install-recommends \
      r-base-core r-bioc-deseq2 r-bioc-edger r-bioc-limma \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir /inputs /work && chmod 1777 /work
WORKDIR /opt/rna
COPY pyproject.toml uv.lock ./
RUN python -m pip install --no-cache-dir uv==0.11.3 \
 && uv sync --locked --no-dev --group image --no-install-project --no-cache
COPY src/rna_harness ./src/rna_harness
RUN uv sync --locked --no-dev --group image --no-editable --no-cache
ENV PATH="/opt/rna/.venv/bin:${PATH}" PYTHONDONTWRITEBYTECODE=1 \
    RNA_INPUTS=/inputs RNA_WORK=/work HOME=/work TMPDIR=/work MPLCONFIGDIR=/work/.cache \
    LC_ALL=C R_ENVIRON_USER=/dev/null R_PROFILE_USER=/dev/null R_DEFAULT_PACKAGES=NULL \
    R_HISTFILE=/dev/null OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 \
    MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1 BLIS_NUM_THREADS=1
USER 65534:65534
WORKDIR /work
RUN python -I -c "import anndata, scanpy, pydeseq2, rna_harness.runner" \
 && Rscript --vanilla -e 'library(DESeq2); library(edgeR); library(limma)'
