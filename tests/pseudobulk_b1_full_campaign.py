"""Run the fixed-size B1 campaign in bounded, independently reproducible shards."""

import argparse
import hashlib
import json
import shutil
import subprocess
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from rna_kernels import scrna_pseudobulk_de as kernel
from rna_kernels.canonical import canonical_json
from tests.pseudobulk_b1_batch import BATCH, REGISTRATION, _aggregate, run_regime
from tests.pseudobulk_b1_calibration import EFFECTS, REGIMES

SHARDS = 24
FULL = REGISTRATION | {"null_studies": 1200, "planted_studies_per_amplitude": 600}
SOURCE = Path(kernel.__file__).resolve().parents[2]
SOURCES = (
    "src/rna_kernels/r/scrna_dreamlet.R",
    "src/rna_kernels/r/scrna_nebula_lemur.R",
    "src/rna_kernels/scrna_pseudobulk_de.py",
    "src/rna_kernels/scrna_primary_pseudobulk.py",
    "src/rna_kernels/bulk_solver_policy.py",
    "tests/pseudobulk_b1_batch.py",
    "tests/pseudobulk_b1_batch.R",
    "tests/pseudobulk_b1_calibration.py",
    "tests/pseudobulk_b1_full_campaign.py",
)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _shard(job):
    directory, image, index, shard, hashes = job
    target = directory / f"{REGIMES[index]}-{shard:02d}.json"
    if any(_sha(SOURCE / name) != expected for name, expected in hashes.items()):
        raise ValueError("Frozen implementation changed")
    if not target.exists():
        staging = target.with_suffix(".partial")
        run_regime(
            staging,
            image,
            index,
            FULL,
            shard,
            SHARDS,
            directory / "drivers",
            directory / "batch.R",
        )
        staging.replace(target)
    return target.name


def campaign(directory, image, workers):
    if not 1 <= workers <= 6:
        raise ValueError("One to six single-CPU R workers supported")
    directory.mkdir(exist_ok=True, parents=True)
    facts = json.loads(subprocess.check_output(["docker", "image", "inspect", image]))[
        0
    ]
    digest = facts["Id"]
    hashes = {name: _sha(SOURCE / name) for name in SOURCES}
    protocol = dict(
        registration=FULL,
        image=digest,
        arch=facts["Architecture"],
        gene_count=48,
        shards_per_regime=SHARDS,
        source_sha256=hashes,
        global_null_upper_limit=0.075,
        planted_fdp_upper_limit=0.07,
        bound_family=(
            "Scorecard 1 delta=.025 / 12, exact one-sided Clopper-Pearson "
            "for null, predictable plug-in empirical Bernstein for planted"
        ),
        selection=(
            "all planned seeds, no exclusions, failed studies assigned worst error"
        ),
        power="directionally correct BH discoveries / all planted genes",
        alpha=0.05,
        prior_pilot_overlap=(
            "First 30 null and 20 planted per amplitude retained "
            "under frozen seed schedule and counted once"
        ),
        diagnostic_only=True,
        evidence_level="L1",
        clinical_release_allowed=False,
    )
    archive = directory / "protocol.json"
    if archive.exists() and archive.read_bytes() != canonical_json(protocol):
        raise ValueError("Existing campaign has different registration or inputs")
    archive.write_bytes(canonical_json(protocol))
    drivers = directory / "drivers"
    drivers.mkdir(exist_ok=True)
    for name in SOURCES[:2]:
        shutil.copyfile(SOURCE / name, drivers / Path(name).name)
    shutil.copyfile(BATCH, directory / "batch.R")
    jobs = [
        (directory, digest, i, k, hashes) for k in range(SHARDS) for i in (0, 1, 2, 3)
    ]
    with ProcessPoolExecutor(workers) as pool:
        for name in pool.map(_shard, jobs, chunksize=1):
            print(name, flush=True)
    metrics = {}
    for regime in REGIMES:
        cases = {}
        for k in range(SHARDS):
            shard = json.loads((directory / f"{regime}-{k:02d}.json").read_bytes())
            if cases.keys() & shard.keys():
                raise ValueError("Duplicate study identifiers across shards")
            cases.update(shard)
        for label, effect in EFFECTS.items():
            n = (
                FULL["planted_studies_per_amplitude"]
                if effect
                else FULL["null_studies"]
            )
            expected = [f"{label}.{j:04d}" for j in range(n)]
            selected = {name: cases.pop(name) for name in expected}
            metrics[f"{regime}.{label}"] = _aggregate(selected, effect)
        if cases:
            raise ValueError("Unexpected studies")
    receipt = dict(
        protocol=protocol,
        protocol_sha256=_sha(archive),
        strata=metrics,
        shard_sha256={f.name: _sha(f) for f in sorted(directory.glob("*-??.json"))},
    )
    (directory / "report.json").write_bytes(canonical_json(receipt))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    campaign(args.directory.resolve(), args.image, args.workers)
