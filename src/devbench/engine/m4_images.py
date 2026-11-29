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

SPATIAL_ARM = "sha256:ddd737f4554c9e87f36ed60b1f28f93bd30e3405203a92c14137f71cecb30680"
SPATIAL_AMD = "sha256:939a2d2a9de1f3e28013829c7ded73c2fe3c2453464ec74569ff24f61fc4d5f3"
SPATIAL_PLATFORMS = {SPATIAL_ARM: "linux/arm64", SPATIAL_AMD: "linux/amd64"}

UPSTREAM = {"nfcore_rnaseq": "nf-core/rnaseq", "nfcore_scrnaseq": "nf-core/scrnaseq"}


def installed_pins(name):
    """Additional licensed/Nextflow images are explicitly admitted by the operator."""
    variable = {
        "nfcore_rnaseq": "DEVBENCH_M4_RNASEQ_IMAGE",
        "nfcore_scrnaseq": "DEVBENCH_M4_SCRNASEQ_IMAGE",
        "multimodal_cuda": "DEVBENCH_M4_MULTIMODAL_CUDA_IMAGE",
        "spatial_cuda": "DEVBENCH_M4_SPATIAL_CUDA_IMAGE",
        "spatial_giotto": "DEVBENCH_M4_SPATIAL_GIOTTO_IMAGE",
        "majiq_v2": "DEVBENCH_M4_MAJIQ_V2_IMAGE",
    }[name]
    value = os.environ.get(variable)
    if value and not re.fullmatch(r"sha256:[a-f0-9]{64}", value):
        raise ValueError("Invalid operator-configured M4 image digest")
    return frozenset([value]) if value else frozenset()


# Config ID verified on the locally built, offline wave 3 worker.
EXTENSION_ARM = (
    "sha256:99bf3d5018f4be988fe149eb6ebe99a8ea779449cf25ad84fef8fb8425c6f43a"
)
EXTENSION_AMD = (
    "sha256:f7c9403a3181451e84f60c775e7fb988415cdf5a3cc5731804df7b28f4ca0701"
)
EXTENSION_PLATFORMS = {EXTENSION_ARM: "linux/arm64", EXTENSION_AMD: "linux/amd64"}
