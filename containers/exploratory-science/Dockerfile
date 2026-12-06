# Reproducible multi-arch digest-pinned exploratory Python runtime (non-root 65534:65534)
FROM python@sha256:cc55e4ded9c95f6ce2133b3d096db43f214d280c2a8af65d83e246c8fa7d168c
ARG TARGETARCH
COPY python-${TARGETARCH}.lock /opt/exploratory/requirements.lock
RUN python3.13 -m pip install --no-cache-dir --no-deps --require-hashes \
      --target=/opt/exploratory/python -r /opt/exploratory/requirements.lock \
 && mkdir -p /inputs /outputs && chmod 0755 /inputs && chmod 1777 /outputs
ENV PYTHONPATH=/opt/exploratory/python \
    PYTHONDONTWRITEBYTECODE=1 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1
LABEL org.opencontainers.image.title="devharness-python-science" \
      org.opencontainers.image.version="2.0.0" \
      org.opencontainers.image.description="Digest-pinned offline Python RNA-seq exploratory runtime"
USER 65534:65534
WORKDIR /outputs
