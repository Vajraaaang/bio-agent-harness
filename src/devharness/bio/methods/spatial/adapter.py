"""Exploratory spatial method. The coordinator retains the design and all attempt evidence."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import BinaryIO, Literal

from shapely.geometry import MultiPolygon

from devharness.bio.estimands.design.inputs import independent
from devharness.bio.estimands.evidence import AuditTrail, Builder, distinct
from devharness.bio.measurement_v3.blocks import LIMIT
from devharness.bio.measurement_v3.errors import operational
from devharness.bio.measurement_v3.model import Node
from devharness.custody.v3.codec import Codec, Refusal, digest_key, require

from .geometry import MAX_EDGES, locate, masks, neighbors
from .measurement import MAX_SPOTS, Position, coordinates, expression
from .model import Analysis, Design, FrameKey, FrameResult, Report, Snapshot, Source, Spot
from .records import observation_map, parameters
from .statistic import components


def validate(codec: Codec, design: Design, snapshot: Snapshot, audit: AuditTrail) -> Node:
    require(
        digest_key(design.artifact) == snapshot.artifact
        and design.admission == snapshot.admission.root(),
        "INPUT_MISMATCH",
    )
    digest_key(design.identity_evidence)
    digest_key(design.assignment_evidence)
    plan = snapshot.admission.read(codec, audit)
    method = codec.decode(snapshot.method)
    fields = method.payload
    require(
        method.name == "MethodIdentity"
        and method.raw == snapshot.method
        and method.digest == design.method
        and fields["method_id"] == "component_moran"
        and fields["method_version"] == "1"
        and fields["upstream_identity"] == "devharness"
        and fields["environment_digest"] == plan.environment
        and fields["supported_assays"] == ["rna"],
        "INVALID_PROCEDURE",
    )
    node = plan.nodes[-1]
    require(
        len(plan.nodes) == 1
        and node.operation == "root"
        and (node.assay, node.unit, node.matrix.format, node.matrix.layer)
        == ("rna", "UMI", "h5ad", "counts")
        and all(row.barcode is not None for row in node.metadata),
        "UNSUPPORTED_DESIGN",
    )
    independent(node.metadata)
    require(
        len(node.metadata) <= MAX_SPOTS
        and len(node.features) <= LIMIT
        and len(design.features) <= 16,
        "RESOURCE_LIMIT",
    )
    distinct(design.features)
    require(set(design.features) <= set(node.features), "KEY_MISMATCH")
    require(design.radius_nm > 0, "INVALID_PROCEDURE")
    require(
        (design.layer, design.scale) in {("counts", "counts"), ("X", "log_normalized")}
        and design.target_sum > 0,
        "UNSUPPORTED_SCALE",
    )
    return node


def partition(
    file: BinaryIO,
    node: Node,
    design: Design,
    positions: tuple[Position, ...],
    polygons: dict[FrameKey, MultiPolygon],
    columns: tuple[int, ...],
) -> dict[FrameKey, list[Spot]]:
    rows = {row.key: row for row in node.metadata}
    frames = {frame.key: frame for frame in design.frames}
    require({p.frame for p in positions} == frames.keys(), "DESIGN_MISMATCH")
    result: dict[FrameKey, list[Spot]] = {key: [] for key in frames}
    for i, (key, p, (depth, values)) in enumerate(
        zip(
            node.matrix.observations,
            positions,
            expression(file, node, design, columns),
            strict=True,
        )
    ):
        row = rows[key]
        frame = frames[p.frame]
        require((row.unit, row.specimen) == (frame.donor, frame.specimen), "UNIT_UNVERIFIED")
        require(frame.physical_unit == p.unit, "DESIGN_MISMATCH")
        result[p.frame].append(locate(frame, polygons[p.frame], key, i, p.local, depth, values))
    return result


def summarize(
    design: Design, groups: dict[FrameKey, list[Spot]], polygons: dict[FrameKey, MultiPolygon]
) -> tuple[FrameResult, ...]:
    results = []
    remaining = MAX_EDGES
    for key, group in groups.items():
        spots = tuple(sorted(group, key=lambda s: s.key))
        edges = neighbors(spots, polygons[key], design.radius_nm, remaining)
        remaining -= len(edges)
        results.append(
            FrameResult(
                frame=key,
                spots=spots,
                included=sum(not s.excluded for s in spots),
                edges=edges,
                components=components(spots, edges, len(design.features)),
            )
        )
    return tuple(results)


@contextmanager
def checking(audit: AuditTrail, condition: str) -> Iterator[None]:
    """Only completed data checks can become design refusals, even on nested retries."""
    ambient = sys.exception()
    with audit.checking(condition):
        try:
            yield
        except Refusal as exc:
            if operational(exc, ambient):
                raise RuntimeError("incomplete spatial analysis") from exc
            raise


def analyze(codec: Codec, source: Source, key: str) -> Analysis:
    """Analyze one independently pinned design. Never accept replacement options or arrays."""
    audit = AuditTrail(digest_key(key))
    with checking(audit, "current public fixture, retained design, admission and method"):
        wire = Builder(codec)
        snapshot = source.resolve(key)
        require(snapshot is not None, "SOURCE_INELIGIBLE")
        assert snapshot is not None
        design = Design.read(snapshot.design)
        require(design.digest() == key, "INPUT_MISMATCH")
        node = validate(codec, design, snapshot, audit)
        columns = tuple(node.matrix.features.index(k) for k in design.features)
        normalization: Literal["none", "library_size"] = (
            "none" if design.layer == "X" else "library_size"
        )
    with checking(audit, "physical masks, keyed coordinates, raw depth and declared layer"):
        polygons = masks(design.frames)
        with source.open(snapshot) as file:
            positions = coordinates(file, node.matrix, design)
            groups = partition(file, node, design, positions, polygons, columns)
        audit.excluded = tuple(
            sorted(s.key for group in groups.values() for s in group if s.excluded)
        )
        frames = summarize(design, groups, polygons)
    with checking(audit, "bounded report, T00 references and current authority at return"):
        report = Report(
            design=key,
            parameters=parameters(wire, design, normalization),
            observation_map=observation_map(wire, node, design, positions),
            features=design.features,
            feature_columns=columns,
            layer=design.layer,
            scale=design.scale,
            target_sum=design.target_sum,
            normalization=normalization,
            radius_nm=design.radius_nm,
            spot_count=len(positions),
            section_count=len({k[:3] for k in groups}),
            donors=tuple(sorted({k[0] for k in groups})),
            included_donors=tuple(sorted({f.frame[0] for f in frames if f.included})),
            frames=frames,
        )
        report.encode()
        require(source.resolve(key) == snapshot, "STALE_REVISION")
        return Analysis(report, wire.freeze())
