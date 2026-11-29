"""Check MuData count ancestry, fit R4 embeddings and test donor expansion."""

from __future__ import annotations

import hashlib
import re
from contextlib import contextmanager
from pathlib import Path

import h5py
import numpy as np
import pandas as pd
import zarr
from anndata import AnnData
from anndata.io import read_elem
from scipy import sparse, stats

from devbench.core._hashing import decode_receipt_json
from devbench.core.count_forensics import declares_count_transform
from rna_kernels.mounted_scrna import _hdf5_storage_totals
from rna_kernels.units import UNKNOWN_UNIT_MARKERS

MODALITIES = {"totalVI": ("rna", "prot"), "MultiVI": ("rna", "atac")}
MAX_ENTRIES = 25_000_000
MAX_CELLS = 250_000
MAX_FEATURES = 250_000
RAW_PORT = re.compile(r"raw_(rna|prot|atac)_[a-z0-9_]{1,48}")
RAW_LABELS = {
    "raw",
    "raw_counts",
    "raw_integer_counts",
    "raw_nonnegative_integer_counts",
    "counts",
    "direct_counts",
    "count_1_raw_counts",
    "count-1",
}
PROCESSING_FIELDS = (
    "representation",
    "representation_class",
    "measurement_scale",
    "count_provenance",
    "transformation",
    "normalization",
    "normalized",
    "transformed",
    "imputed",
    "rounded",
)
TRANSFORM_KEYS = {"log1p", "normalize_total", "lognorm", "sctransform", "scale_data"}


@contextmanager
def _store(path):
    if path.is_dir():
        yield zarr.open_group(str(path), mode="r")
    else:
        with h5py.File(path, "r") as store:
            yield store


def _index(group, limit):
    key = group.attrs["_index"]
    dataset = group[key]
    if len(dataset.shape) != 1 or not 0 < dataset.shape[0] <= limit:
        raise ValueError("axis exceeds worker budget")
    index = pd.Index(read_elem(dataset))
    if (
        not index.is_unique
        or index.hasnans
        or any(not isinstance(v, str) or not v.strip() for v in index)
    ):
        raise ValueError("invalid or duplicated MuData axis")
    return index


def _labels(obs, column, size):
    item = obs[column]
    if item.attrs.get("encoding-type") == "categorical":
        if item["categories"].size > size or item["codes"].shape != (size,):
            raise ValueError("invalid categorical observation")
    elif getattr(item, "shape", None) != (size,):
        raise ValueError("invalid observation column")
    values = pd.Series(read_elem(item), dtype="string").str.strip()
    if values.isna().any() or values.str.lower().isin(UNKNOWN_UNIT_MARKERS).any():
        raise ValueError(f"missing {column} identity")
    return values.to_numpy(dtype=str)


def _check_processing_label(value, kind, field):
    semantic = field in {
        "representation",
        "representation_class",
        "measurement_scale",
        "count_provenance",
    }
    if not semantic and isinstance(value, (bool, np.bool_)) and not value:
        return
    if isinstance(value, bytes):
        value = value.decode("utf-8")
    accepted = (
        RAW_LABELS if kind == "raw" else RAW_LABELS | {"sum", "count_preserving_sum"}
    )
    if not semantic:
        accepted = accepted | {"untransformed", "unmodified", "identity", "none"}
    if (
        not isinstance(value, str)
        or value.strip().casefold().replace(" ", "_") not in accepted
    ):
        raise ValueError("COUNT-1 processing history is transformed or unknown")


def _check_x_history(uns, kind):
    if uns is None:
        return
    if any(key in uns for key in TRANSFORM_KEYS):
        raise ValueError("COUNT-1 conflicts with recorded X transformation")
    for group in (uns, uns.get("provenance")):
        if group is None or not hasattr(group, "keys"):
            continue
        for key in PROCESSING_FIELDS:
            if key in group:
                field = group[key]
                if getattr(field, "shape", None) != ():
                    raise ValueError("unknown COUNT-1 processing declaration")
                _check_processing_label(field[()], kind, key)


def _check_processing_metadata(mod, item, slot, kind):
    # Scanpy's uns/log1p records processing of X. It does not describe another
    # independently acquired layer in the same AnnData object.
    if declares_count_transform(slot, None) or slot.casefold() in TRANSFORM_KEYS:
        raise ValueError("COUNT-1 conflicts with recorded layer transformation")
    containers = [item.attrs]
    if slot == "X":
        containers.append(mod.attrs)
        _check_x_history(mod.get("uns"), kind)
    for attrs in containers:
        for key in PROCESSING_FIELDS:
            if key in attrs:
                _check_processing_label(attrs[key], kind, key)


def _matrix(mod, slot, shape, budget, kind):
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", slot) or slot in {".", ".."}:
        raise ValueError("invalid COUNT-1 slot")
    item = mod["X"] if slot == "X" else mod["layers"][slot]
    _check_processing_metadata(mod, item, slot, kind)
    if hasattr(item, "shape"):
        actual, entries = tuple(item.shape), int(item.size)
    else:
        actual, entries = tuple(item.attrs["shape"]), int(item["data"].size)
    if actual != shape or entries > budget[0]:
        raise ValueError("matrix shape mismatch or worker budget exceeded")
    budget[0] -= entries
    matrix = sparse.csr_matrix(read_elem(item))
    matrix.check_format(full_check=True)
    values = matrix.data
    if (
        values.dtype.kind not in "iuf"
        or not matrix.has_canonical_format
        or not np.isfinite(values).all()
        or np.any(values < 0)
        or np.any(values >= 2**31)
        or np.any(values != np.floor(values))
    ):
        raise ValueError("COUNT-1 requires canonical nonnegative integer measurements")
    matrix = matrix.astype(np.int64)
    matrix.eliminate_zeros()
    return matrix


def count_slot_sha256(modality, cells, features, matrix):
    """Bind ordered axes, modality, and exact integer CSR values for a raw slot."""
    digest = hashlib.sha256()
    for axis in ((modality,), cells, features):
        digest.update(len(axis).to_bytes(8, "big"))
        for label in axis:
            encoded = label.encode()
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
    for array in (matrix.indptr, matrix.indices, matrix.data):
        digest.update(np.asarray(array, dtype="<i8").tobytes())
    return digest.hexdigest()


def _parents(node):
    if not isinstance(node, dict):
        raise ValueError("invalid COUNT-1 node")
    if node.get("kind") == "raw":
        if node.keys() != {"kind", "sha256", "source_port", "source_sha256"}:
            raise ValueError("raw COUNT-1 roots require an independent acquisition")
        return []
    if node.get("kind") != "sum":
        raise ValueError("transformed or unknown COUNT-1 ancestor")
    parents = node.get("parents")
    if (
        node.keys() != {"kind", "parents"}
        or type(parents) is not list
        or not parents
        or any(not isinstance(parent, str) for parent in parents)
        or len(set(parents)) != len(parents)
    ):
        raise ValueError("invalid COUNT-1 sum")
    return parents


def _node_order(nodes, root):
    if type(nodes) is not dict or not 1 <= len(nodes) <= 32:
        raise ValueError("invalid COUNT-1 ancestry")
    order: list[str] = []

    def visit(slot, ancestors):
        if slot in ancestors or slot not in nodes:
            raise ValueError("broken or cyclic COUNT-1 ancestry")
        if slot in order:
            raise ValueError("overlapping COUNT-1 ancestry contributions")
        for parent in _parents(nodes[slot]):
            visit(parent, ancestors | {slot})
        order.append(slot)

    visit(root, set())
    if set(order) != set(nodes):
        raise ValueError("unreachable COUNT-1 nodes")
    return order


def _verify_acquisition(name, node, cells, features, current, available, seen, budget):
    port = node["source_port"]
    match = RAW_PORT.fullmatch(port) if isinstance(port, str) else None
    if match is None or match[1] != name or port not in available:
        raise ValueError("missing or reused COUNT-1 acquisition port")
    path = available.pop(port)
    slot_sha = count_slot_sha256(name, cells, features, current)
    if slot_sha != node["sha256"] or slot_sha in seen:
        raise ValueError("unbound or duplicated COUNT-1 acquisition matrix")
    with path.open("rb") as stream:
        source_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        if source_sha != node["source_sha256"] or source_sha in seen:
            raise ValueError("unbound or reused COUNT-1 acquisition file digest")
        stream.seek(0)
        with h5py.File(stream, "r") as source:
            _hdf5_storage_totals(source)
            if source.attrs.get("encoding-type") != "anndata":
                raise ValueError("COUNT-1 acquisition requires a separate AnnData H5AD")
            if not cells.equals(
                _index(source["obs"], MAX_CELLS)
            ) or not features.equals(_index(source["var"], MAX_FEATURES)):
                raise ValueError("COUNT-1 acquisition axes differ from MuData slot")
            measured = _matrix(source, "X", current.shape, budget, "raw")
            if (current != measured).nnz:
                raise ValueError("COUNT-1 slot differs from acquisition measurements")
    seen.update((source_sha, slot_sha))


def _verified_modality(name, mod, cells, record, available, seen, budget):
    features = _index(mod["var"], MAX_FEATURES)
    if not cells.equals(_index(mod["obs"], MAX_CELLS)):
        raise ValueError("unaligned modality cell identities")
    if set(record) != {"root", "nodes"}:
        raise ValueError("invalid modality ancestry record")
    root, nodes = record["root"], record["nodes"]
    matrices: dict = {}
    shape = len(cells), len(features)
    for slot in _node_order(nodes, root):
        node = nodes[slot]
        current = _matrix(mod, slot, shape, budget, node["kind"])
        if node["kind"] == "raw":
            _verify_acquisition(
                name, node, cells, features, current, available, seen, budget
            )
        else:
            total = sparse.csr_matrix(shape, dtype=np.int64)
            for key in node["parents"]:
                total += matrices[key]
            if (total != current).nnz:
                raise ValueError("COUNT-1 sum differs from its measured parents")
        matrices[slot] = current
    return AnnData(
        matrices[root], obs=pd.DataFrame(index=cells), var=pd.DataFrame(index=features)
    )


def _read_modalities(store, manifest, selected, acquisitions):
    cells = _index(store["obs"], MAX_CELLS)
    mod = store["mod"]
    measured = set(mod.keys()) - {"airr"}
    if (
        not set(selected) <= measured <= {"rna", "prot", "atac"}
        or set(manifest) != measured
    ):
        raise ValueError("per-modality COUNT-1 ancestry required for every count slot")
    budget = [MAX_ENTRIES]
    offsets = pd.DataFrame(index=cells)
    selected_data = {}
    seen: set[str] = set()
    for name in sorted(measured):
        data = _verified_modality(
            name, mod[name], cells, manifest[name], acquisitions, seen, budget
        )
        depth = np.asarray(data.X.sum(axis=1)).ravel()
        if np.any(depth <= 0):
            raise ValueError(f"empty {name} library has no finite offset")
        offsets[name] = np.log(depth)
        if name in selected:
            selected_data[name] = data
    if acquisitions:
        raise ValueError("COUNT-1 acquisitions not referenced by selected inputs")
    captures = None
    if "capture_id" in store["obs"]:
        captures = _labels(store["obs"], "capture_id", len(cells))
    return selected_data, offsets, captures


def _hardware(allow_cpu, cells, features, captures, epochs):
    import torch

    if torch.cuda.is_available():
        return "gpu", None
    if not allow_cpu:
        return None, "cuda_unavailable_cpu_not_enabled"
    if captures is None:
        return None, "cpu_budget_requires_capture_ids"
    if (
        cells > 25_000
        or cells * features > 50_000_000
        or len(set(captures)) > 4
        or epochs > 20
    ):
        return None, "cpu_budget_exceeded"
    return "cpu", None


def _fit(model, data, captures, accelerator, epochs, seed):
    import mudata
    import scvi

    scvi.settings.seed = seed
    if model == "totalVI":
        # TOTALVI's empirical protein-background prior fits a dense GMM.
        protein = data["prot"]
        if protein.n_obs * protein.n_vars > MAX_ENTRIES:
            raise ValueError("dense protein prior exceeds worker budget")
        protein.X = protein.X.toarray().astype(np.float32)
    mdata = mudata.MuData(data)
    if captures is not None:
        mdata.obs["capture_id"] = captures
    cls = {"totalVI": scvi.model.TOTALVI, "MultiVI": scvi.model.MULTIVI}[model]
    secondary = "protein_layer" if model == "totalVI" else "atac_layer"
    cls.setup_mudata(
        mdata,
        modalities={"rna_layer": "rna", secondary: MODALITIES[model][1]},
        batch_key="capture_id" if captures is not None else None,
    )
    fit = cls(mdata)
    fit.train(
        max_epochs=epochs,
        accelerator=accelerator,
        devices=1,
        enable_progress_bar=False,
        enable_checkpointing=False,
        logger=False,
        **({"reduce_lr_on_plateau": False} if model == "totalVI" else {}),
    )
    latent = np.asarray(fit.get_latent_representation())
    if (
        latent.ndim != 2
        or latent.shape[0] != mdata.n_obs
        or not latent.shape[1]
        or not np.isfinite(latent).all()
    ):
        raise ValueError("invalid model latent representation")
    return pd.DataFrame(latent, index=mdata.obs_names).add_prefix("latent_")


def _integrate(inputs, params, outputs):
    if not {"mudata", "ancestry"} <= inputs.keys() or set(params) - {
        "model",
        "allow_cpu",
        "max_epochs",
        "seed",
    }:
        raise ValueError("invalid multimodal ports or parameters")
    model = params.get("model", "totalVI")
    epochs, seed = params.get("max_epochs", 20), params.get("seed", 0)
    allow_cpu = params.get("allow_cpu", False)
    if (
        type(epochs) is not int
        or not 1 <= epochs <= 400
        or type(seed) is not int
        or not 0 <= seed < 2**32
        or type(allow_cpu) is not bool
        or model not in MODALITIES
    ):
        raise ValueError("invalid multimodal model or training budget")
    if inputs["ancestry"].stat().st_size > 65536:
        raise ValueError("ancestry manifest too large")
    manifest = decode_receipt_json(inputs["ancestry"].read_bytes())
    if manifest.keys() != {"modalities"}:
        raise ValueError("invalid per-modality ancestry manifest")
    with _store(inputs["mudata"]) as store:
        data, offsets, captures = _read_modalities(
            store,
            manifest["modalities"],
            MODALITIES[model],
            {
                port: path
                for port, path in inputs.items()
                if port not in {"mudata", "ancestry"}
            },
        )
    offsets.to_csv(outputs / "modality-offsets.tsv", sep="\t", index_label="cell_id")
    features = sum(d.n_vars for d in data.values())
    accelerator, reason = _hardware(allow_cpu, len(offsets), features, captures, epochs)
    result = {
        "model": model,
        "clinical_release_allowed": False,
        "count_inference_allowed": False,
        "modality_log_library_offsets": "modality-offsets.tsv",
        "modalities": list(offsets.columns),
    }
    if reason:
        return {**result, "status": "deferred", "deferred_reason": reason}
    embedding = _fit(model, data, captures, accelerator, epochs, seed)
    embedding.to_csv(outputs / "latent.tsv", sep="\t", index_label="cell_id")
    return {
        **result,
        "status": "completed",
        "accelerator": accelerator,
        "max_epochs": epochs,
        "seed": seed,
        "representation": "R4",
        "output_representations": {"latent.tsv": "integrated_latent_or_graph"},
    }


def _donor_contrast(rows, contrast):
    reference, target = (
        rows.loc[rows["arm"] == arm, "expanded_fraction"].to_numpy() for arm in contrast
    )
    # Independent donors, two-sided permutation test of mean donor fractions.
    effect = float(target.mean() - reference.mean())
    if np.all(rows["expanded_fraction"] == rows["expanded_fraction"].iloc[0]):
        p = 1.0
    else:
        test = stats.permutation_test(
            (target, reference),
            lambda a, b, axis: a.mean(axis=axis) - b.mean(axis=axis),
            vectorized=True,
            permutation_type="independent",
            n_resamples=9999,
            batch=32,
            random_state=0,
            alternative="two-sided",
        )
        p = float(test.pvalue)
    return {"target_minus_reference": effect, "p_value": p, "q_value": p}


def _replication(donors, contrast, lodo):
    counts = donors.groupby("arm", observed=True).size().to_dict()
    result = {"donors_per_arm": counts, "claim_ceiling": "E2", "lodo": []}
    if contrast is None:
        return {**result, "inference": "within_donor_descriptive"}
    if (
        type(contrast) is not list
        or len(contrast) != 2
        or len(set(contrast)) != 2
        or set(contrast) != set(counts)
    ):
        raise ValueError(
            "contrast must identify both observed arms in reference-target order"
        )
    if min(counts.values()) < 3:
        return {
            **result,
            "inference": "within_donor_descriptive",
            "deferred_reason": "fewer_than_three_independent_donors_per_arm",
        }
    result.update(
        inference="donor_level_permutation",
        contrast=contrast,
        **_donor_contrast(donors, contrast),
    )
    if lodo and min(counts.values()) >= 4:
        result["lodo"] = [
            {"held_out": donor, **_donor_contrast(donors.drop(donor), contrast)}
            for donor in donors.index
        ]
    elif lodo:
        result["lodo_deferred_reason"] = "fewer_than_four_donors_per_arm"
    return result


def _repertoire(inputs, params, outputs):
    if set(inputs) != {"mudata"} or set(params) - {"contrast", "lodo"}:
        raise ValueError("invalid repertoire ports or parameters")
    lodo = params.get("lodo", False)
    if type(lodo) is not bool:
        raise ValueError("lodo must be boolean")
    with _store(inputs["mudata"]) as store:
        obs = store["mod"]["airr"]["obs"]
        cells = _index(obs, MAX_CELLS)
        rows = pd.DataFrame(
            {c: _labels(obs, c, len(cells)) for c in ("clone_id", "donor_id", "arm")},
            index=cells,
        )
    if (rows.groupby("donor_id")["arm"].nunique() != 1).any():
        raise ValueError("donor crosses arms in an independent-groups comparison")
    import scirpy

    labels = scirpy.tl.clonal_expansion(
        AnnData(obs=rows.copy()),
        target_col="clone_id",
        expanded_in="donor_id",
        breakpoints=(1,),
        inplace=False,
    )
    if not rows.index.equals(labels.index) or not labels.isin(["<= 1", "> 1"]).all():
        raise ValueError("invalid Scirpy expansion assignment")
    rows["expanded"] = labels == "> 1"
    donors = rows.groupby("donor_id", observed=True).agg(
        arm=("arm", "first"),
        n_cells=("expanded", "size"),
        expanded_fraction=("expanded", "mean"),
    )
    result = _replication(donors, params.get("contrast"), lodo)
    donors.to_csv(outputs / "donor-expansion.tsv", sep="\t")
    return {
        "status": "completed",
        "engine": "Scirpy",
        "clinical_release_allowed": False,
        **result,
    }


def execute(
    operation: str, inputs: dict[str, Path], parameters: dict, outputs: Path
) -> dict:
    outputs.mkdir(exist_ok=True)
    if operation == "multimodal_integration":
        return _integrate(inputs, parameters, outputs)
    if operation == "repertoire_expansion":
        return _repertoire(inputs, parameters, outputs)
    raise ValueError("unknown multimodal operation")
