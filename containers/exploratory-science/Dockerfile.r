# Reproducible multi-arch digest-pinned Bioconductor R runtime (non-root 65534:65534)
FROM bioconductor/bioconductor_docker@sha256:821dbf9ac119eac41f177531c7ca8fc7084c99c04eb218a1aa7f52cb63bad5d9
ARG TARGETARCH
LABEL org.opencontainers.image.title="devharness-r-bioconductor" \
      org.opencontainers.image.version="2.0.0" \
      org.opencontainers.image.description="Digest-pinned offline Bioconductor R runtime"
ENV R_LIBS_USER=/opt/exploratory/R \
    TMPDIR=/tmp \
    VECLIB_MAXIMUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    MKL_NUM_THREADS=1
COPY r-science-${TARGETARCH}.lock.json /opt/exploratory/r-package-lock.json
COPY install-r-science.R verify-r-science.R /opt/exploratory/
RUN apt-get update && apt-get install -y --no-install-recommends python3 \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /opt/exploratory/R /inputs /outputs \
 && chmod 0755 /inputs && chmod 1777 /outputs \
 && Rscript --vanilla /opt/exploratory/install-r-science.R \
 && Rscript --vanilla /opt/exploratory/verify-r-science.R
USER 65534:65534
WORKDIR /outputs
