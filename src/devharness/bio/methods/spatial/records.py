"""T00 revision 1 records linked to the exact fixture design and keyed alignment."""

from devharness.bio.estimands.evidence import Builder
from devharness.bio.measurement_v3.model import Node, align
from devharness.custody.v3.codec import canonical

from .measurement import Position
from .model import Design, Frame


def frame_record(wire: Builder, frame: Frame) -> str:
    columns = ("x_nm", "y_nm", "one")
    transform = wire.add(
        "Matrix",
        rows=wire.axis(("x_nm", "y_nm")),
        columns=wire.axis(columns),
        values=wire.values(columns, frame.transform),
    )
    return wire.add(
        "Frame",
        donor=frame.donor,
        specimen=frame.specimen,
        section=frame.section,
        coordinate_frame=frame.coordinate_frame,
        physical_unit=frame.physical_unit,
        transform=transform,
    )


def parameters(wire: Builder, design: Design, normalization: str) -> str:
    frames = [frame_record(wire, f) for f in design.frames]
    mask = wire.artifact(
        "spatial-mask-nm",
        canonical(
            [
                dict(frame=key, regions=[p.model_dump(mode="json") for p in f.regions])
                for key, f in zip(frames, design.frames, strict=True)
            ]
        ),
    )
    reference = wire.definition(
        "component-moran/1",
        dict(
            weights="binary-undirected",
            null="uniform-within-connected-component",
            condition_on=["graph", "component", "observed-values"],
            mean="-1/(n-1)",
            inference=False,
        ),
    )
    options = wire.add(
        "SpatialOptions",
        layer=design.layer,
        scale=design.scale,
        frames=frames,
        mask=mask,
        normalization=normalization,
        reference_null=reference,
    )
    return wire.parameters(
        {
            "design": design.model_dump(mode="json"),
            "transform": "log1p-target-over-raw-library",
            "radius_nm": design.radius_nm,
            "target_sum": design.target_sum,
        },
        options=options,
    )


def observation_map(
    wire: Builder, node: Node, design: Design, positions: tuple[Position, ...]
) -> str:
    ordered = align(node)
    ids = []
    for i, j in zip(ordered.metadata_rows, ordered.expression_rows, strict=True):
        row = node.metadata[i]
        _, _, section, coordinate_frame = positions[j].frame
        ids.append(
            wire.add(
                "Observation",
                observation_id=row.key,
                sample_id=row.sample,
                library_id=row.library,
                aliquot_id=row.aliquot,
                specimen_id=row.specimen,
                biological_unit_id=row.unit,
                relatedness_block_id=row.block,
                treatment_group=row.arm,
                collection_time=row.time,
                batch_id=row.batch,
                tissue=None,
                section_id=section,
                coordinate_frame_id=coordinate_frame,
                assignment_evidence=design.assignment_evidence,
                identity_evidence=design.identity_evidence,
            )
        )
    return wire.add(
        "ObservationMap",
        axis=wire.axis(ordered.observations),
        observations=ids,
        permutation=list(ordered.expression_rows),
    )
