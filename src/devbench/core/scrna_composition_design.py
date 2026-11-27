"""Identifiable composition designs and explicitly declared rooted population trees."""

from __future__ import annotations

import numpy as np


def design_matrix(data, baseline, paired, adjust_batch, covariates=()):
    rows = data.samples
    conditions = sorted({row.condition for row in rows} - {baseline})
    if not conditions or baseline not in {row.condition for row in rows}:
        raise ValueError("unsupported_condition_design")
    donors = _validate_blocks(rows, conditions, paired, adjust_batch)
    columns = {
        f"condition_{i}": [int(r.condition == c) for r in rows]
        for i, c in enumerate(conditions)
    }
    for label, levels, values in (
        ("donor", donors[1:] if paired else [], [r.biological_unit_id for r in rows]),
        (
            "batch",
            sorted({r.batch for r in rows})[1:] if adjust_batch else [],
            [r.batch for r in rows],
        ),
    ):
        for index, level in enumerate(levels):
            columns[f"{label}_{index}"] = [int(v == level) for v in values]
    columns.update(_covariate_columns(rows, covariates))
    if len(columns) > 128 or len(columns) + 1 >= len(rows):
        raise ValueError("unsupported_composition_design_dimension")
    matrix = np.column_stack((np.ones(len(rows)), *columns.values()))
    if np.linalg.matrix_rank(matrix) != matrix.shape[1]:
        raise ValueError("nonestimable_composition_design")
    return conditions, columns


def _validate_blocks(rows, conditions, paired, adjust_batch):
    donors = sorted({r.biological_unit_id for r in rows})
    pairs = {(r.biological_unit_id, r.condition) for r in rows}
    if len(pairs) != len(rows):
        raise ValueError("duplicate_donor_condition_profile")
    if paired and len(pairs) != len(donors) * (1 + len(conditions)):
        raise ValueError("paired_design_requires_complete_donor_blocks")
    if not paired and len(donors) != len(rows):
        raise ValueError("repeated_biological_unit")
    if adjust_batch and any(r.batch is None for r in rows):
        raise ValueError("missing_batch")
    if adjust_batch and len({r.batch for r in rows}) < 2:
        raise ValueError("batch_has_one_level")
    if adjust_batch and len({r.batch for r in rows}) > 128:
        raise ValueError("unsupported_composition_design_dimension")
    if paired and len(donors) >= 128:
        raise ValueError("unsupported_composition_design_dimension")
    return donors


def _covariate_columns(rows, names):
    columns = {}
    if len(set(names)) != len(names):
        raise ValueError("duplicate_composition_covariate")
    for i, name in enumerate(names):
        values = [r.covariates.get(name) for r in rows]
        if any(v is None for v in values) or len(set(values)) <= 1:
            raise ValueError("missing_or_constant_composition_covariate")
        if all(isinstance(v, str) for v in values):
            levels = sorted(set(values))
            if len(levels) + len(columns) > 128:
                raise ValueError("unsupported_composition_design_dimension")
            for j, level in enumerate(levels[1:]):
                columns[f"cov_{i}_{j}"] = [int(v == level) for v in values]
        elif all(type(v) in (int, float) for v in values):
            columns[f"cov_{i}"] = values
        else:
            raise ValueError("mixed_composition_covariate_types")
    return columns


def tree_axis(leaves, parents):
    """Validate a single rooted branching tree with every observed leaf exactly once."""
    nodes = set(parents) | set(parents.values())
    roots = nodes - set(parents)
    inner = set(parents.values())
    if len(roots) != 1 or nodes - inner != set(leaves):
        raise ValueError("tree_leaves_or_root_mismatch")
    root = next(iter(roots))
    children = {n: [] for n in inner}
    for child, parent in parents.items():
        children[parent].append(child)
    if any(len(ch) < 2 for ch in children.values()):
        raise ValueError("tree_contains_unary_node")
    reached = set()
    pending = [root]
    while pending:
        node = pending.pop()
        reached.add(node)
        pending.extend(children.get(node, ()))
    if reached != nodes:
        raise ValueError("tree_contains_cycle")
    return root, children
