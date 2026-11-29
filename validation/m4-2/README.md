# M4-2 spatial reference cohorts

[The ADR-37 manifest](spatial_reference_cohorts.json) binds each spatial section to the donor named by the data provider. Its SHA-256 values cover the two bundled metadata files. Kuppe section archives have version-specific Zenodo URLs, provider sizes and MD5 checksums. The LIBD download URLs come from a pinned revision of the authors' data loader. Every unobserved archive has a null local SHA-256. The manifest includes a SpatialData 0.8+ conversion plan. Execution on public molecular data and independent biological validation remain pending.

| Cohort | Study donors | Donors in Visium metadata | Sections | Donors with multiple sections | Verified metadata SHA-256 |
| --- | ---: | ---: | ---: | ---: | --- |
| Kuppe 2022 | 23 | 20 | 28 | 5 | `848e0f28e4e4296dce3d53b4f40442311568210a577cadde12b75e54edbc6ebd` |
| Huuki-Myers 2024 spatialDLPFC | 10 | 10 | 30 | 10 | `84f27820c79aff05788974553bc3284f769ffe36dc501a7f143200f3cb5cfb10` |

Kuppe's `hca_sample_id` identifies the section and `patient` identifies the biological unit. P2, P3 and P9 each contributed three sections. P6 and P15 each contributed two. The Visium metadata include four control donors and 16 infarction donors. A patient can contribute multiple sampled zones. `major_labl` is a section label. A spot-level pathology benchmark still needs independently identified and registered annotations. CC BY 4.0 applies to both cited Zenodo deposits. [Official Visium record](https://zenodo.org/records/6580069) · [Study snRNA and snATAC references](https://zenodo.org/records/6578047) · [Kuppe et al.](https://doi.org/10.1038/s41586-022-05060-x)

For spatialDLPFC, each `subjects` value has anterior, middle and posterior sections. The exact `sample_id` retains the authors' repeat suffixes. All donors in this metadata file are controls. The study mapped BayesSpace domains to layers using the earlier Maynard cohort's manual annotations. An ARI or NMI claim against independent histology for these 30 sections requires matching spot-level annotations. The project documents public access and requests citation of the paper. The repository licenses its software under Artistic-2.0. An explicit data license for the linked R objects is unverified. The manifest records the public Globus and NIMH NDA routes separately. [Pinned sample metadata](https://github.com/LieberInstitute/spatialDLPFC/blob/c9dfac534ad3c6b475716718485776ec3f5c86e8/processed-data/rdata/spe/01_build_spe/spe_sample_info.csv) · [Project description and access terms](https://github.com/LieberInstitute/spatialDLPFC/blob/c9dfac534ad3c6b475716718485776ec3f5c86e8/README.md) · [Repository license](https://github.com/LieberInstitute/spatialDLPFC/blob/c9dfac534ad3c6b475716718485776ec3f5c86e8/LICENSE) · [Huuki-Myers et al.](https://doi.org/10.1126/science.adh1938)

## Offline synthetic mirrors

The mirrors preserve donor membership, the section annotation and the donor-level arm. Counts, cell references, tissue fragments, coordinates and spot-level truth are synthetic. Each section contains 42 spots on two disconnected rectangular tissue fragments in synthetic coordinate units. Each reference contains 120 synthetic cells across three cell types and the same 96 genes as the spatial matrix. The cardiac mirror has three simulated domains. The cortical mirror has seven. Each domain has a distinct known cell-type mixture. The two generators use independent, fixed seeds.

Run from the project checkout or pass `manifest_directory=Path(...)` to `reference_cohort` or `synthetic_mirror` in an installed environment. That directory must contain the manifest and the chosen cohort's original metadata CSV. The loader checks the metadata digest, section membership and donor counts before use. The default directory is the checkout's `validation/m4-2`. New reference directories publish atomically.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from devbench.core.spatial_reference_cohorts import (
    synthetic_mirror,
    write_synthetic_reference,
)
from rna_kernels.spatial_io import stage_spatial_inputs, verify_spatial_stage

with TemporaryDirectory() as scratch:
    root = Path(scratch)
    for cohort in ("kuppe_2022", "spatialDLPFC"):
        stage = stage_spatial_inputs(
            root / cohort / "spatial",
            *synthetic_mirror(cohort),
            provenance={"kind": "synthetic", "cohort": cohort},
        )
        write_synthetic_reference(root / cohort / "reference", cohort)
        print(cohort, verify_spatial_stage(stage)["n_spots"])
```

The staging example yields 1,176 and 1,260 synthetic spots, respectively. It exercises file custody and matrix orientation at L1. Clinical release is permanently disabled.

## Calibration and numerical replay

The frozen campaign generated 1,200 independent negative-binomial studies, each with 32 null genes, two disconnected tissue lobes and a 100-fold difference in expected capture depth. The primary endpoint was a study with at least one BH discovery at 0.05. The one-sided Clopper–Pearson bound uses the frozen family error allowance of 0.025 divided over four tracks. All 38,400 estimates were available on each final track. [Frozen protocol](depth-protocol-v2.json) · [Complete results](depth-nnsvg/depth-results.json) · [Regime decisions](regime-status.json)

| Track | Studies with a discovery | Upper bound | Raw p ≤ 0.05 |
| --- | ---: | ---: | ---: |
| Depth-conditioned SPARK-X | 18 / 1,200 | 0.02619474 | 1,806 / 38,400 |
| Unadjusted SPARK-X | 1,200 / 1,200 | 1 | 38,388 / 38,400 |
| Unadjusted Moran’s I | 1,200 / 1,200 | 1 | 30,469 / 38,400 |
| nnSVG (E4) | 1,200 / 1,200 | 1 | 22,913 / 38,400 |

Only the depth-conditioned mixture SPARK-X result qualifies at L2 for error control in this null regime. The benchmark contains no positive-effect power endpoint. The first runtime lacked nnSVG. The recovered campaign ran nnSVG and reproduced every original Moran and SPARK-X p/q pair. Raw batches, the intervention record and the independent verifier are retained. From the checkout root, run `.venv/bin/python validation/m4-2/depth-nnsvg/verify.py`. [Initial results](depth-results.json) · [Recovery custody](depth-nnsvg/recovery-custody.json)

The final digest-pinned Linux workers reproduced all three SVG tracks on study 0, with byte-identical same-architecture replay and zero cross-architecture parity violations. The amd64 run used emulation on an arm64 Mac. The omnibus tests have no directional coefficient. The replay compares depth correlation as a separate diagnostic. The reference for nnSVG was the separately fitted comparator. The SPARK-X references came from the primary campaign. For an independent replay, pass `--replay-study-zero --image <arm64-config-digest> --parity-image <amd64-config-digest> --out <new-directory>` to `scripts/benchmark_m4_spatial_depth_null.py`. [Registered worker inventories](worker-images.json) · [Per-track reference and replay hashes](release-worker-replay.json)

The default 11-kernel mixture was singular on the synthetic mirrors’ regular grids. The retained default results have missing estimates. An explicit exploratory single-projection fit then produced both tracks for 2,688 Kuppe and 2,880 spatialDLPFC gene-section pairs. Its calibration status remains L1. [Original failure](svg-mixture-grid-failure.json) · [Exploratory grid protocol](svg-grid-protocol.json) · [Mirror outputs](svg-mirrors.json)

## Mounted spatial validation

The arm64 CPU worker ran Banksy with Harmony and spacexr RCTD on both synthetic mirrors. Against the planted labels, Banksy NMI was 0.614 in the Kuppe mirror and 0.859 in spatialDLPFC. Mean absolute error against the planted proportions was 0.00687 and 0.03149 respectively for full-mode RCTD. The earlier native endpoint-deletion diagnostics held the learned representation fixed. The final comparative Banksy path relearns the representation after deleting every spot and section from the omitted donor. Unmatched or ambiguous domain identities produce missing refit estimates. [Native results](domain-mirror-summary.json) · [Archived native outputs](domains-native-evidence.tar.gz)

On a 42-spot synthetic section, full, doublet and multi RCTD returned weights for all spots. The doublet run retained its classification and cell-type calls for every spot. The worker records native convergence fields when spacexr provides them. The bounded CPU Cell2location smoke test used two training epochs. CUDA execution remains unverified. The optional Giotto worker is bound by setting `DEVBENCH_M4_SPATIAL_GIOTTO_IMAGE` to its inspected image ID. [RCTD outputs](rctd-mode-results.json.gz) · [Runtime versions and digests](worker-images.json)

The portable coordinator source archive retains spatial registration, intake and graph interfaces. The complete wheel also carries the two R drivers, the OCI-only execution modules and the offline reference-fixture builder. OCI image contents are verified independently against their pinned digests.

The mounted MCP gradient run preserved both SPARK-X tracks and persisted the aim-bound `capture_depth_confounded` release hold. The Delaunay graph discarded 28 cross-gap edges and retained two connected components. The Kuppe mirror met the replication floor with four control and 16 infarction donors. The worker executed 20 whole-donor Banksy refits. Degenerate full-fit endpoint variance prevented a comparative inference, and Gate 2 reported `VETO_UNASSESSED_LODO`. The 10-donor, control-only spatialDLPFC run recorded its CPU RCTD fallback and descriptive endpoint sensitivities. Each archived result is linked to its accepted run receipt, frozen plan, input projection, and OCI digest. [Mounted run summaries](mounted-evidence.json) · [Receipts and outputs](mounted-evidence.tar.gz)

The installed control-plane Python registered synthetic stores written by SpatialData 0.8.0 with both Zarr v2 and sharded Zarr v3 metadata. In the two-store inspection measurement, peak control-plane RSS was 258,916,352 bytes. The Linux RCTD worker had a 2 GiB cgroup limit. Its observed peak at the sampling point was 1,859,432,448 bytes. [Resource observations](resource-check.json)

## Regression verification

The final acceptance panel passed 309 cases. Four optional native-format or graph checks ran separately in the SpatialData/Squidpy environment. The dedicated mounted suite passed all 21 cases, the pure-Python CI panel passed 189, and installed-wheel verification passed 632 with 49 skips. The unfiltered run started during implementation and recorded 14,226 passes, 141 failures, four setup errors, and 756 skips. The clean-base comparison and stable-checkout reruns account for every failing node. [Commands and checks](checks.json) · [Node-by-node comparison](regression-comparison.tsv)
