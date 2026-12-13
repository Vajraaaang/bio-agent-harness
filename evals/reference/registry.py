"""T05 inventory. No network, automatic staging or route to promote an assessment."""

from dataclasses import dataclass
from typing import Literal

PREREQUISITES = (
    "Operator-approved version, license, permitted use and file digests, provenance, "
    "preprocessing, sample and related-unit maps, disjoint partitions, independent "
    "reference, frozen metrics, tolerances and refusal rules."
)


@dataclass(frozen=True)
class Benchmark:
    key: str
    resource: str
    source: Literal["public_observation", "technical_reference"]
    required_inputs: str
    check: str
    limit: str
    refusal: str
    prerequisites: str = PREREQUISITES
    exposed: Literal[True] = True
    status: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"
    reason: str = "No approved frozen resource manifest or independent assessment"


BENCHMARKS = (
    Benchmark(
        "D01",
        "airway GSE52778",
        "public_observation",
        "Counts and four pair identities",
        "Permute keys and reconstruct paired estimates and design",
        "Public cell lines",
        "Missing or substituted partner",
    ),
    Benchmark(
        "D02",
        "SEQC GSE47774",
        "technical_reference",
        "ERCC concentrations and mixture map",
        "ERCC and 3:1 versus 1:3 mixture direction",
        "Sites are technical replicates",
        "Sites counted as patients",
    ),
    Benchmark(
        "D03",
        "Kang GSE96583 / Kang18_8vs8",
        "public_observation",
        "Eight donor pairs, raw roots and population labels",
        "Independently sum donor × condition × population and remove partners",
        "No demonstrated randomization law",
        "Unpaired analysis or invented randomization",
    ),
    Benchmark(
        "D04",
        "TENxBrainData",
        "public_observation",
        "Full ~1.3M cell matrix and chunk plan",
        "Measure memory, throughput and deterministic restart parity",
        "Scale test only",
        "Incomplete stream or resource overrun",
    ),
    Benchmark(
        "D05",
        "Full DLPFC Visium",
        "public_observation",
        "12 sections and three donors",
        "Rebuild frame-specific adjacency and section sensitivity",
        "Serial sections share donors",
        "Tutorial subset, cross-frame edge or n=12 donors",
    ),
    Benchmark(
        "D06",
        "Stephenson E-MTAB-10026",
        "public_observation",
        "Site, severity, repeat and technical metadata",
        "Audit covariates and unit links",
        "Comparability unresolved",
        "Unverified harmonization or repeated units",
    ),
    Benchmark(
        "D07",
        "Ren GSE158055",
        "public_observation",
        "Processed counts and phenotype records",
        "Check ancestry, overlap, compatibility and missing covariates",
        "Processed scale requires proof",
        "Unknown overlap or incompatible phenotype",
    ),
    Benchmark(
        "D08",
        "V2 E9.5 and E10.5 motor neurons",
        "public_observation",
        "Both matrices, label provenance and verified embryo map",
        "Recount descriptive detections and challenge batch substitution",
        "Marker lists are expectations only",
        "Embryo DE without independently mapped units",
    ),
    Benchmark(
        "D09",
        "RNAontheBENCH PMC4914128",
        "technical_reference",
        "Spike-ins and independent quantitative reference",
        "Separate spike-in concordance from endogenous results",
        "No endogenous biological truth",
        "Generalization from technical concordance",
    ),
)


@dataclass(frozen=True)
class Gate:
    gate: str
    justification: str
    status: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"


def release_gates() -> tuple[Gate, ...]:
    """The suite itself cannot observe a complete workflow or certify release."""
    return (
        Gate("software_correctness", "Requires independent full-workflow verification"),
        Gate("custody_integrity", "No V3 recovery or event reconciliation trials"),
        Gate("runtime_durability", "Long run and interruption evidence absent"),
        Gate("privacy_isolation", "No protected channel assessment"),
        Gate("migration_compatibility", "Historical byte preservation and rollback pending"),
        Gate("biological_design_validity", "No approved cohort and realized design assessment"),
        Gate("estimator_qualification", "No independent locked estimator trials"),
        Gate("adaptive_inference_qualification", "Whole-policy trials and justification pending"),
        Gate("external_replication_qualification", "No independent validation cohorts"),
    )
