"""Stage measured per-unit cell counts from a bound H5AD observation axis."""

from collections import Counter
from hashlib import sha256
from pathlib import Path

import h5py
import numpy as np

from rna_kernels.canonical import canonical_json

from .population_data import _annotation, _node, bound_query_file
from .scrna_composition import (
    MAX_COMPOSITION_CELL_TYPES,
    MAX_COMPOSITION_PROFILES,
    CompositionInput,
    CompositionObservationSpec,
    CompositionSample,
)
from .scrna_qc_selection import AcceptedQCSelection

_MAX_H5AD_BYTES = 512 * 1024**2
_MAX_METADATA_BYTES = 64 * 1024**2
_MAX_CELLS = 250_000


def _observation_columns(
    group: h5py.Group, names: tuple[str, ...], covariates: tuple[str, ...]
) -> tuple[tuple[list[str], ...], int]:
    index_name = group.attrs.get("_index", "_index")
    index = _node(group, index_name)
    if (
        not isinstance(index, h5py.Dataset)
        or index.ndim != 1
        or not 1 <= len(index) <= _MAX_CELLS
        or index_name in (*names, *covariates)
    ):
        raise ValueError("Composition requires a bounded, separate observation ID axis")
    remaining = _MAX_METADATA_BYTES
    result: list[list[str]] = []
    for name in (index_name, *names):
        values, size = _annotation(_node(group, name), len(index), remaining)
        remaining -= size
        if any(
            not isinstance(value, str) or value.strip() != value for value in values
        ):
            raise ValueError(
                "Composition requires complete explicit observation labels"
            )
        result.append(list(values))
    if len(set(result[0])) != len(index):
        raise ValueError("Composition observation identifiers must be unique")
    return tuple(result), remaining


def _numeric_column(node, size, budget):
    if node.shape != (size,) or node.nbytes > budget or node.dtype.kind not in "iuf":
        raise ValueError("Invalid numeric composition covariate shape, size or dtype")
    values = node[:]
    if not np.isfinite(values).all():
        raise ValueError("Composition covariates must be finite and complete")
    if values.dtype.kind in "iu" and (
        np.any(values > 2**53) or np.any(values < -(2**53))
    ):
        raise ValueError("Composition integer covariate exceeds exact float precision")
    return values, node.nbytes


def _categorical_values(element, size, budget):
    levels, codes = _node(element, "categories"), _node(element, "codes")
    if (
        not isinstance(levels, h5py.Dataset)
        or levels.ndim != 1
        or not 1 <= len(levels) <= size
        or not isinstance(codes, h5py.Dataset)
        or codes.shape != (size,)
        or codes.dtype.kind not in "iu"
        or codes.nbytes > budget
    ):
        raise ValueError("Unsupported categorical composition covariate encoding")
    indices = codes[:]
    if np.any(indices < 0) or np.any(indices >= len(levels)):
        raise ValueError("Composition covariates must be finite and complete")
    budget -= codes.nbytes
    if levels.dtype.kind in "iuf":
        numeric, used = _numeric_column(levels, len(levels), budget)
        # Numeric category labels are factors, even when the labels are ordered.
        labels = list(map(str, numeric.tolist()))
    else:
        labels, used = _annotation(levels, len(levels), budget)
    if any(not isinstance(v, str) or v.strip() != v for v in labels) or len(
        set(labels)
    ) != len(labels):
        raise ValueError(
            "Composition covariate categories must be unique explicit labels"
        )
    return (labels[i] for i in indices), codes.nbytes + used


def _covariate_values(element, size, budget):
    if isinstance(element, h5py.Dataset) and element.dtype.kind in "iuf":
        return _numeric_column(element, size, budget)
    if isinstance(element, h5py.Group):
        encoding = element.attrs.get("encoding-type")
        if encoding == "categorical":
            return _categorical_values(element, size, budget)
        if encoding in ("nullable-integer", "nullable-float"):
            mask = _node(element, "mask")
            if (
                not isinstance(mask, h5py.Dataset)
                or mask.dtype.kind != "b"
                or mask.shape != (size,)
                or mask.nbytes > budget
                or np.any(mask[:])
            ):
                raise ValueError("Composition covariates must be finite and complete")
            values = _node(element, "values")
            if not isinstance(values, h5py.Dataset):
                raise ValueError("Invalid nullable numeric composition covariate")
            column, used = _numeric_column(values, size, budget - mask.nbytes)
            return column, used + mask.nbytes
    values, used = _annotation(element, size, budget)
    if any(not isinstance(v, str) or v != v.strip() for v in values):
        raise ValueError("Composition covariate labels must be complete and explicit")
    return values, used


def _profile_covariates(obs, names, donors, groups, remaining):
    profiles: dict[tuple[str, str], dict[str, str | float]] = {}
    for name in names:
        values, used = _covariate_values(_node(obs, name), len(donors), remaining)
        remaining -= used
        for donor, condition, value in zip(donors, groups, values, strict=True):
            profile = profiles.setdefault((donor, condition), {})
            scalar = value if isinstance(value, str) else float(value)
            if profile.setdefault(name, scalar) != scalar:
                raise ValueError(
                    "Composition covariate varies within a donor-condition profile"
                )
            if len(profiles) > MAX_COMPOSITION_PROFILES:
                raise ValueError(
                    "Observed profile count exceeds the composition axis bound"
                )
    return profiles


def read_observed_composition(
    path: Path,
    declaration: CompositionObservationSpec,
    *,
    qc_selection: AcceptedQCSelection | None = None,
) -> CompositionInput:
    if path.suffix.casefold() != ".h5ad":
        raise ValueError("Expected a H5AD observation source")
    names = (
        declaration.biological_unit_column,
        declaration.condition_column,
        declaration.cell_type_column,
    )
    with (
        bound_query_file(path, declaration.source_sha256, _MAX_H5AD_BYTES) as stream,
        h5py.File(stream, "r") as handle,
    ):
        observation_group = _node(handle, "obs")
        if not isinstance(observation_group, h5py.Group):
            raise ValueError("Expected a complete H5AD observation metadata group")
        names_with_batch = (
            (*names, declaration.batch_column) if declaration.batch_column else names
        )
        raw_columns, remaining = _observation_columns(
            observation_group, names_with_batch, declaration.covariates
        )
        cells, donors, groups, types, *extra = raw_columns
        covariates = _profile_covariates(
            observation_group, declaration.covariates, donors, groups, remaining
        )
    batches: dict[tuple[str, str], str] = {}
    if extra:
        for donor, group, batch in zip(donors, groups, extra[0], strict=True):
            if batches.setdefault((donor, group), batch) != batch:
                raise ValueError("Composition profile spans multiple declared batches")
    columns = (cells, donors, groups, types)
    if qc_selection is not None:
        columns = _select_composition_cells(columns, declaration, qc_selection)
    return _aggregate(
        *columns,
        declaration,
        batches=batches,
        covariates=covariates,
        qc_selection=qc_selection,
    )


def _select_composition_cells(
    columns: tuple[list[str], list[str], list[str], list[str]],
    declaration: CompositionObservationSpec,
    selection: AcceptedQCSelection,
) -> tuple[list[str], list[str], list[str], list[str]]:
    cells, donors, groups, _ = columns
    flags = selection.align(declaration.source_sha256, cells)
    retained = [
        (cell, donor, group, label)
        for cell, donor, group, label, keep in zip(*columns, flags, strict=True)
        if keep
    ]
    if {(donor, group) for _, donor, group, _ in retained} != set(
        zip(donors, groups, strict=True)
    ):
        raise ValueError("Accepted QC removed every cell from a composition profile")
    retained_cells, retained_donors, retained_groups, retained_types = zip(
        *retained, strict=True
    )
    return (
        list(retained_cells),
        list(retained_donors),
        list(retained_groups),
        list(retained_types),
    )


def _aggregate(
    cells: list[str],
    donors: list[str],
    groups: list[str],
    types: list[str],
    declaration: CompositionObservationSpec,
    *,
    qc_selection: AcceptedQCSelection | None = None,
    batches: dict[tuple[str, str], str],
    covariates: dict[tuple[str, str], dict[str, str | float]],
) -> CompositionInput:
    cell_types = tuple(sorted(set(types)))
    if len(cell_types) > MAX_COMPOSITION_CELL_TYPES:
        raise ValueError("Observed cell-type count exceeds the composition axis bound")
    role_document = declaration.model_dump(mode="json")
    if qc_selection is not None:
        role_document["qc_selection"] = qc_selection.binding.model_dump(mode="json")
        role_document["qc_mask_sha256"] = qc_selection.mask_sha256()
    assignments = sha256(canonical_json({"kind": "cell_labels", **role_document}))
    units = sha256(canonical_json({"kind": "biological_units", **role_document}))
    counts: dict[tuple[str, str], Counter[str]] = {}
    for cell, donor, group, label in zip(cells, donors, groups, types, strict=True):
        counts.setdefault((donor, group), Counter())[label] += 1
        if len(counts) > MAX_COMPOSITION_PROFILES:
            raise ValueError(
                "Observed profile count exceeds the composition axis bound"
            )
        assignments.update(b"\n" + canonical_json([cell, label]))
        units.update(b"\n" + canonical_json([cell, donor, group]))
    rows = tuple(
        CompositionSample(
            biological_unit_id=donor,
            condition=group,
            batch=batches.get((donor, group)),
            covariates=covariates.get((donor, group), {}),
            cells_observed=by_type.total(),
            counts=tuple(by_type[label] for label in cell_types),
        )
        for (donor, group), by_type in sorted(counts.items())
    )
    return CompositionInput(
        source_sha256=declaration.source_sha256,
        cell_label_source_sha256=assignments.hexdigest(),
        biological_unit_mapping_sha256=units.hexdigest(),
        biological_unit=declaration.biological_unit,
        cell_types=cell_types,
        samples=rows,
    )
