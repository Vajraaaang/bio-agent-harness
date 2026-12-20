# Layer 1: Biological Integrity, Kernels & Visualization (`bio/`)

RNA-seq measurement auditing, experimental design verification, Tier 1 statistical kernels, historical calibration verification, falsification probes, critic review, out-of-core storage, and deterministic figure rendering. Imports only `custody` and external scientific libraries.

## Core Modules

| Module | Responsibility |
| --- | --- |
| [`measurement.py`](measurement.py) | 4-class measurement taxonomy, `COUNT-1` ancestry forensics back to raw nonnegative integer counts, and H5AD `layers/counts` auto-discovery. |
| [`design.py`](design.py) | Non-`eval` formula parser, raw & RMS-standardized condition numbers (`cond <= 1000`), rational alias proof, donor/biological-unit forensics, and `E_ABSTAIN` answerability gates. |
| [`multiplicity.py`](multiplicity.py) | Benjamini–Hochberg, BY, Holm, and `stageR` OFDR multiplicity adjustment plus finite tabular verification. |
| [`probes.py`](probes.py) | Post-fit falsification probes (`FP-LODO`, `FP-COMP`, `FP-AMBIENT`, `FP-DEPTH`, `FP-NULL`). |
| [`critic.py`](critic.py) | Outcome-blind review and `ClaimType` gating. Current decisions are limited to L1 execution and custody. |
| [`calibration.py`](calibration.py) & `calibration/manifests.json` | Verifies the historical Ed25519 calibration manifest. Even exact matches confer no current scientific authority. |
| [`snapshot.py`](snapshot.py) | Dynamic SHA-256 runtime snapshots across all Tier 1 Python kernels. |
| [`storage.py`](storage.py) | Bounded out-of-core expression storage across H5AD, Zarr v3, Parquet, CSV/TSV, and 10x MTX. |

## Subpackages

- **`kernels/`** — Typed registry (`registry.py`) and 11 registered Tier 1 kernels + shared numerical primitives: `bulk_de.py`, `scrna_pseudobulk.py`, `matrix_audit.py`, `dataset_transform.py`, `countsplit.py`, `spatial.py`, `scrna_ccc.py`, `perturbation_multimodal.py`, `meta_analysis.py`, `pathways_network.py`, `nb_irls.py`, `normalization.py`, `rank_sensitivity.py`, and `streaming_rle.py`.
- **`viz/`** — `PlotSpecV2` contract (`plot_spec.py`), shared scientific palettes (`palettes.py`), validated interactive Plotly JSON builder (`plotly_builder.py`), and deterministic Matplotlib/Cairo exporter for SVG, PDF, and PNG (`exporter.py`).
