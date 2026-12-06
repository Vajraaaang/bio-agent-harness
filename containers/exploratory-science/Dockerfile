# Reproducible multi-arch exploratory Python runtime (non-root 65534:65534)
FROM python@sha256:cc55e4ded9c95f6ce2133b3d096db43f214d280c2a8af65d83e246c8fa7d168c
ARG TARGETARCH
COPY python-${TARGETARCH}.lock verify_python.py /opt/exploratory/
RUN python3.13 -m pip install --no-cache-dir --target=/opt/exploratory/python \
      numpy pandas pyarrow scipy scikit-learn statsmodels zarr h5py anndata \
      scanpy matplotlib seaborn polars plotly mudata spatialdata tiledbsoma \
      umap-learn harmonypy python-igraph leidenalg \
 && mkdir -p /inputs /outputs && chmod 0755 /inputs && chmod 1777 /outputs
ENV PYTHONPATH=/opt/exploratory/python \
    PYTHONDONTWRITEBYTECODE=1 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1
RUN PYTHONPATH=/opt/exploratory/python python3.13 /opt/exploratory/verify_python.py
LABEL org.opencontainers.image.title="devharness-python-science" \
      org.opencontainers.image.version="2.0.0" \
      org.opencontainers.image.description="Offline Python 3.13 RNA-seq exploratory runtime"
USER 65534:65534
WORKDIR /outputs
