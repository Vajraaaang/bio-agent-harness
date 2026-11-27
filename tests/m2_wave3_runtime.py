"""Locate the already-installed wave-three image without pulling a tag."""

import platform
import shutil
import subprocess
from functools import cache

from devharness_controlled.native_contracts import M2_WAVE3_IMAGES


@cache
def available_image(arch=None):
    if arch is None:
        arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(
            platform.machine(), platform.machine()
        )
    pin = M2_WAVE3_IMAGES.get("linux/" + arch.removeprefix("linux/"))
    if not pin or not shutil.which("docker"):
        return None
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", pin],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return pin if result.returncode == 0 and result.stdout.strip() == pin else None
