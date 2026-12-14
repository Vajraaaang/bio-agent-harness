"""Public software-fixture compiler. No fitting, custody writes or permission decisions."""

from hashlib import sha256
from math import isfinite, log

from devharness.bio.estimands.evidence import AuditTrail, Builder, distinct
from devharness.bio.estimands.family import Comparison, freeze_family
from devharness.bio.estimands.question import objective
from devharness.bio.measurement_v3.model import Keys, Plan, align
from devharness.custody.v3.codec import Codec, digest_key, require

from .binding import DesignInputs
from .inputs import Controls, Request, Source, measurement, membership, population
from .matrix import Layout, layout
from .realization import Candidate, candidate, compare
from .records import method, model_options, selection, template


def normalization(plan: Plan, controls: Controls, design: Layout) -> tuple[float, ...]:
    """Only current, independently supplied fixed exposure sizes. No fitted normalization."""
    distinct([e.key for e in controls.exposures])
    sizes = {e.key: e.size for e in controls.exposures}
    require(
        sizes.keys() == set(plan.nodes[-1].matrix.observations)
        and all(isfinite(v) and v > 0 for v in sizes.values()),
        "INVALID_PROCEDURE",
    )
    return tuple(log(sizes[r.key]) for r in design.rows)


def pairing(wire: Builder, design: Layout, paired: bool) -> str | None:
    if not paired:
        return None
    rows = design.rows
    return wire.add(
        "PairingMap",
        pairs=[
            dict(unit=u, first=rows[i * 2].key, second=rows[i * 2 + 1].key)
            for i, u in enumerate(design.units)
        ],
    )


def compile_design(codec: Codec, source: Source, raw: bytes) -> Candidate:
    """Rebuild from authenticated live facts. Pin the returned digest outside this process."""
    audit = AuditTrail(sha256(raw).hexdigest())
    with audit.checking("closed fixture request and current host scope"):
        wire = Builder(codec)
        request = Request.read(raw)
        key = digest_key(request.source)
        snapshot = source.resolve(key)
        require(snapshot is not None and snapshot.digest() == key, "INPUT_MISMATCH")
        assert snapshot is not None
        controls = Controls.read(snapshot.controls.encode())
        profile = controls.profile
        registered = method(wire, profile, snapshot.method)
    plan = snapshot.admission.read(codec, audit)
    q = request.question
    node = plan.nodes[-1]
    aligned = align(node)
    with audit.checking("method, endpoint, arm orientation, scale and complete selector"):
        measurement(plan, profile)
        require(q.arms == profile.arms, "DESIGN_MISMATCH")
        obj = objective(wire, profile.scope, q, request.mode)
        groups = membership(plan)
        population(plan, controls, q, groups)
    ordered = tuple(sorted(node.metadata, key=lambda r: (str(r.unit), r.key)))
    spec = request.formula
    design = layout(ordered, q, spec, profile, controls.incomplete_units, audit)
    with audit.checking("fixed exposure offsets and blind feature mask"):
        offsets = normalization(plan, controls, design)
        included: Keys = controls.included_features
        kept = set(included)
        require(
            included and tuple(k for k in aligned.features if k in kept) == included, "KEY_MISMATCH"
        )
    with audit.checking("frozen cohort, formula, hypothesis family and comparison protocol"):
        frozen = template(
            wire, profile, registered, q, spec, ordered, node.matrix.observations, design, key
        )
        panel = Comparison(
            estimand=obj.estimand,
            null=obj.null,
            contrast=frozen.contrast,
            population=q.testing_population,
            time=q.time or "unrestricted",
            direction=q.direction,
        )
        family = freeze_family(wire, aligned.features, (panel,))
        options = model_options(wire, obj, frozen, controls.minimum_cells)
        parameters = wire.parameters({}, options=options, adjustment=family.key)
        require(
            (request.benchmark is not None) == (request.mode == "benchmark"), "INVALID_PROCEDURE"
        )
        protocol = (
            selection(wire, profile, request.benchmark, parameters) if request.benchmark else None
        )
        pairs = pairing(wire, design, spec.kind == "paired")
        result = candidate(
            wire,
            q,
            profile,
            obj,
            frozen,
            design,
            family,
            parameters,
            protocol,
            key,
            plan,
            sha256(snapshot.admission.proof).hexdigest(),
            groups,
            included,
            offsets,
            audit,
            pairs,
        )
    with audit.checking("current T06 authority and dependencies at handoff"):
        require(source.resolve(key) == snapshot, "STALE_REVISION")
    return result


def verify_consumption(
    codec: Codec, source: Source, raw: bytes, retained: str, actual: bytes
) -> DesignInputs:
    """Compare an independent observation of the estimator's input to the retained freeze."""
    result = compile_design(codec, source, raw)
    return compare(
        result, retained, actual, AuditTrail(result.inputs.request, result.inputs.excluded)
    )
