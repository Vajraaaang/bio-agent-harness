"""Pinned in-process conformance worker over the current T10 public software-fixture port."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from struct import pack

import numpy as np

from devharness.bio.estimands.design import compiler, opened
from devharness.bio.estimands.design.inputs import Admission as DesignAdmission
from devharness.bio.estimands.design.inputs import Profile, Request, Source
from devharness.bio.estimands.design.realization import Candidate
from devharness.bio.measurement_v3.blocks import Block, blocks
from devharness.bio.measurement_v3.model import Node, Plan
from devharness.bio.methods.bulk.diagnostics import Fit
from devharness.bio.methods.bulk.fit import fit_counts
from devharness.bio.methods.bulk.results import Report, report
from devharness.bio.methods.fisher.candidate import Screen, exact, screen_fixture
from devharness.bio.methods.pseudobulk.membership import Projection, Roster, check_roster, reconcile
from devharness.bio.methods.registry import Method
from devharness.custody.v3.codec import Refusal, canonical, digest_key, require
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.storage import Cache, Scope
from devharness.runtime.storage import Source as Artifact
from devharness.runtime.storage.access import Access
from devharness.runtime.storage.admission import RETAIN, Admission, Binding, fingerprint, live

from .pins import Pins, pin

STREAM = "offline.expression.fixtures.v1"


@dataclass(frozen=True, slots=True)
class Trial:
    """Host-retained scope. The authorization subject includes the admitted artifact and use."""

    method: Method
    design: str
    roster: Roster | None = None
    preflight: str | None = None
    premises: bytes | None = None

    def subject(self, scope: Scope) -> str:
        require(type(self.method) is Method, "INVALID_PROCEDURE")
        return sha256(
            canonical(
                [
                    "expression.trial/1",
                    scope.model_dump(mode="json"),
                    self.method.value,
                    digest_key(self.design),
                    self.roster.digest() if self.roster else None,
                    self.preflight,
                    sha256(self.premises).hexdigest() if self.premises is not None else None,
                ]
            )
        ).hexdigest()


def _check_method(pins: Pins, profile: Profile, method: bytes) -> None:
    expected = pins.registration.identity
    require(
        method == expected.raw
        and profile.method == expected.digest
        and profile.implementation == expected.payload["implementation_digest"]
        and profile.environment == pins.environment,
        "INVALID_PROCEDURE",
    )


@dataclass(frozen=True, slots=True)
class Checked:
    candidate: Candidate
    admission: DesignAdmission
    arms: tuple[str, str]
    screen: Screen | None = None


def _count_fit(method: Method, checked: Checked, projection: Projection) -> tuple[Fit, ...]:
    data = checked.candidate.inputs
    require(data.log_offsets is not None, "DESIGN_MISMATCH")
    included = set(data.included)
    return fit_counts(
        method,
        np.asarray(projection.values, dtype=np.uint64),
        np.asarray(data.x),
        np.asarray(data.c),
        np.asarray(data.log_offsets),
        tuple(k in included for k in data.features),
    )


def _archive(result: Report, pins: Pins, trial: Trial, raw: bytes) -> bytes:
    """Length-prefixed bounded objects. Keep single T00 envelopes within the codec limit."""
    bundles = (pins.evidence, pins.registration.evidence, result.design.evidence, result.evidence)
    records = [r.raw for bundle in bundles for r in bundle.records]
    objects = [item for bundle in bundles for item in bundle.objects]
    header = canonical(
        dict(
            version="expression.archive/1",
            clinical_release_allowed=False,
            attempt=result.attempt,
            preflight=trial.preflight,
            records=len(records),
            objects=len(objects),
            results=[r.digest for r in result.rows],
        )
    )
    chunks = (
        header,
        raw,
        result.design.inputs.encode(),
        trial.roster.encode() if trial.roster else b"",
        trial.premises or b"",
        *records,
        *objects,
    )
    return b"".join(pack("<Q", len(chunk)) + chunk for chunk in chunks)


class FixtureWorker:
    """Trusted local callable only. No executable request, path, cache, scheduler or vault."""

    def __init__(
        self, coordinator: Coordinator, admission: Admission, scope: Scope, artifact: Artifact
    ):
        self.cache = Cache(coordinator, admission)
        self.admission = admission
        self.scope = scope
        self.artifact = artifact
        self.codec = coordinator.store.codec

    def counts(self, trial: Trial, source: Source, raw: bytes, actual: bytes) -> Report:
        require(
            type(trial.method) is Method
            and trial.method in (Method.PYDESEQ, Method.LEGACY)
            and trial.preflight is None
            and trial.premises is None,
            "INVALID_PROCEDURE",
        )
        request = Request.read(raw)
        q = request.question
        require(q.direction == "two_sided", "UNSUPPORTED_CLAIM")
        require((q.selector is None) == (trial.roster is None), "DESIGN_MISMATCH")

        def verify(pins: Pins) -> Checked:
            design = compiler.compile_design(self.codec, source, raw)
            data = compiler.verify_consumption(self.codec, source, raw, trial.design, actual)
            snapshot = source.resolve(request.source)
            require(
                data == design.inputs and snapshot and snapshot.digest() == request.source,
                "INPUT_MISMATCH",
            )
            assert snapshot
            _check_method(pins, snapshot.controls.profile, snapshot.method)
            if trial.roster is not None:
                assert q.selector
                check_roster(
                    trial.roster,
                    Plan.read(snapshot.admission.manifest),
                    data,
                    q.arms,
                    q.time,
                    q.testing_population,
                    q.selector.mode == "all_cells",
                )
            return Checked(design, snapshot.admission, q.arms)

        return self._run(trial, raw, verify)

    def sharp_fixture(
        self, trial: Trial, source: opened.FixtureSource, raw: bytes, actual: bytes
    ) -> Report:
        """Diagnostic only. T07 must already hold a consumed, synthetic public fixture."""
        require(
            trial.method is Method.FISHER
            and trial.roster is None
            and trial.preflight is not None
            and trial.premises is not None,
            "INVALID_PROCEDURE",
        )
        assert trial.premises is not None
        screen = screen_fixture(self.codec, source, raw, trial.premises)
        pre = screen.preflight
        require(pre.digest == trial.preflight, "INPUT_MISMATCH")

        def verify(pins: Pins) -> Checked:
            _check_method(pins, pre.snapshot.enrollment.profile, pre.snapshot.method)
            design = opened.realize_fixture(self.codec, source, raw, pre.digest)
            data = opened.verify_fixture(self.codec, source, raw, pre.digest, trial.design, actual)
            observed = source.consumed(pre.digest)
            require(data == design.inputs and observed, "INPUT_MISMATCH")
            assert observed
            return Checked(design, observed.admission, pre.request.question.arms, screen)

        return self._run(trial, raw, verify)

    def _current(self, access: Access, subject: str, binding: Binding, plan: Plan) -> bool:
        return (
            access.port.authorize(access.actor, "authorized", subject)
            and access.port.authorize(access.actor, "snapshot", binding.manifest)
            and live(access.port, plan, binding, self.admission.curator)
        )

    def _binding(self, access: Access, plan: Plan, cut: DesignAdmission) -> Binding:
        refs = access.source.counts
        binding = self.admission.curator.resolve(plan.digest())
        require(
            binding
            and refs
            and refs.revision == cut.revision
            and cut.manifest == plan.encode()
            and refs.proof == sha256(cut.proof).hexdigest()
            and fingerprint(binding) == cut.authority
            and binding.cohort == cut.cohort,
            "INPUT_MISMATCH",
        )
        assert binding and refs
        revision, receipt = next(self.admission.history(cut.revision - 1))
        require(revision == cut.revision and receipt.encode() == cut.receipt, "INPUT_MISMATCH")
        for key in (cut.authority, *(sha256(raw).hexdigest() for raw in binding.sources)):
            access.files.stamps[key] = access.files.objects.verify(key, None)
        return binding

    def _projection(
        self, access: Access, checked: Checked, plan: Plan, roster: Roster | None
    ) -> Projection:
        cut = checked.admission
        with self.admission.pages(cut.revision, cut.manifest) as page:

            def read(node: Node) -> Iterator[Block]:
                access.check()
                if node == plan.nodes[-1]:
                    n = len(node.matrix.observations)
                    for start in range(0, n, 100):
                        yield from page(start, min(100, n - start))
                else:
                    with access.files.open(node.matrix.content, node.matrix.size) as file:
                        yield from blocks(file, node.matrix)
                access.check()

            return reconcile(plan, checked.candidate.inputs, read, roster)

    def _run(self, trial: Trial, raw: bytes, verify: Callable[[Pins], Checked]) -> Report:
        access = Access(self.cache.c, self.scope, self.artifact)
        pins = pin(self.codec, trial.method)
        subject = trial.subject(access.scope)
        require(access.port.authorize(access.actor, "authorized", subject), "FORBIDDEN")
        with access.store.objects.pin():
            plan, proof = self.cache.verify(access)
            require(
                plan.environment == pins.environment
                and not any(a.transposed for a in proof.audits),
                "INPUT_MISMATCH",
            )
            checked = verify(pins)
            pins.registration.check_realization(checked.candidate.inputs, plan)
            binding = self._binding(access, plan, checked.admission)

            def current() -> bool:
                return self._current(access, subject, binding, plan)

            require(current(), "FORBIDDEN")
            rev, _ = access.store.domain_read(STREAM)
            attempt = sha256(canonical([STREAM, rev + 1, subject])).hexdigest()
            start = access.port.clock()
            entry = dict(
                version="expression.attempt/1",
                attempt=attempt,
                subject=subject,
                started=start,
                clinical_release_allowed=False,
            )
            access.commit(STREAM, rev, canonical(entry | dict(state="started")), current)
            try:
                projected = self._projection(access, checked, plan, trial.roster)
                require(current() and pin(self.codec, trial.method) == pins, "INPUT_MISMATCH")
                access.check()
                fits = (
                    exact(checked.screen, checked.candidate.inputs, projected)
                    if checked.screen
                    else _count_fit(trial.method, checked, projected)
                )
                result = report(
                    self.codec,
                    attempt,
                    access.port.clock(),
                    checked.candidate,
                    trial.design,
                    projected,
                    trial.method,
                    checked.arms,
                    fits,
                )
                require(
                    verify(pins) == checked and pin(self.codec, trial.method) == pins,
                    "STALE_REVISION",
                )
                payload = _archive(result, pins, trial, raw)
                key = sha256(payload).hexdigest()
                access.store.stage(BytesIO(payload), key, len(payload), retain_until=RETAIN)
                access.files.stamps[key] = access.files.objects.verify(key, len(payload))
                access.commit(
                    STREAM, rev + 1, canonical(entry | dict(state="recorded", archive=key)), current
                )
                return result
            except Refusal as exc:
                failure = canonical(entry | dict(state="refused", reason=str(exc)))
                access.store.domain_compare_exchange(access.actor, STREAM, rev + 1, failure)
                raise
