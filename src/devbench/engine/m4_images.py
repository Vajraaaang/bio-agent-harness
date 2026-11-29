"""M4 OCI config digests. Optional installations are trusted daemon configuration."""

import os
import re

BULK_IMAGE = "sha256:01cfa118b10edf0bdd06114fa769dc9c3886cf2edcff4b3cbe66c4ff07a619e9"
AMD64_BULK_IMAGE = (
    "sha256:175b7621f619b3de36bb6e3837ae2ba640b1e7d80cfc9beaa6f5f1f478868230"
)
BULK_PLATFORMS = {
    BULK_IMAGE: "linux/arm64",
    AMD64_BULK_IMAGE: "linux/amd64",
}

SPATIAL_ARM = "sha256:a3ec01287b9bbeb521a5390bd75e5a8a640e2b9e6c3b5a9e089a5c7d1ba4d3b0"
SPATIAL_AMD = "sha256:85aa957872ecbbca30e55725b483200d62ebf467d02cd578b29f6a8e8a1b1d61"
SPATIAL_PLATFORMS = {SPATIAL_ARM: "linux/arm64", SPATIAL_AMD: "linux/amd64"}

UPSTREAM = {"nfcore_rnaseq": "nf-core/rnaseq", "nfcore_scrnaseq": "nf-core/scrnaseq"}


def installed_pins(name):
    """Additional licensed/Nextflow images are explicitly admitted by the operator."""
    variable = {
        "nfcore_rnaseq": "DEVBENCH_M4_RNASEQ_IMAGE",
        "nfcore_scrnaseq": "DEVBENCH_M4_SCRNASEQ_IMAGE",
        "spatial_cuda": "DEVBENCH_M4_SPATIAL_CUDA_IMAGE",
        "spatial_giotto": "DEVBENCH_M4_SPATIAL_GIOTTO_IMAGE",
        "majiq_v2": "DEVBENCH_M4_MAJIQ_V2_IMAGE",
    }[name]
    value = os.environ.get(variable)
    if value and not re.fullmatch(r"sha256:[a-f0-9]{64}", value):
        raise ValueError("Invalid operator-configured M4 image digest")
    return frozenset([value]) if value else frozenset()
