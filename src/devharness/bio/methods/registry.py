"""Closed T11 catalog. A method identity conveys neither permission nor qualification."""

from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from pathlib import Path

from devharness.bio.estimands.design.binding import DesignInputs
from devharness.bio.estimands.evidence import Builder, Evidence
from devharness.bio.measurement_v3.model import Plan
from devharness.custody.v3.codec import Codec, Record, canonical, digest_key, require


class Method(StrEnum):
    PYDESEQ = "pydeseq2.genewise.wald"
    LEGACY = "devharness.nb-irls.wald-f"
    FISHER = "devharness.paired-sharp-null"


@dataclass(frozen=True, slots=True)
class Registration:
    identity: Record
    manifest: Record
    evidence: Evidence

    def check_realization(self, data: DesignInputs, plan: Plan) -> None:
        """Intersect the current host's T07 checks with the method's own pinned predicate."""
        records = {r.digest: r.payload for r in self.evidence.records}
        method = self.identity.payload
        predicate = records[method["design_requirements"]]
        limits = records[predicate["regimes"]]
        allowed = records[predicate["designs"]]["kinds"]
        measurements = records[predicate["measurements"]]
        target = plan.nodes[-1]
        require(
            data.method == self.identity.digest
            and data.environment == method["environment_digest"]
            and plan.digest() == data.measurement
            and target.assay in method["supported_assays"]
            and "software_fixture" in predicate["sources"]
            and predicate["measurements"] == method["measurement_requirements"]
            and predicate["assumptions"] == method["statistical_assumptions"],
            "INVALID_PROCEDURE",
        )
        require(
            measurements["count_only"]
            and target.kind in measurements["kinds"]
            and ("SOURCE_ATTESTED" if target.operation == "root" else "VERIFIED_DERIVATION")
            in measurements["evidence"],
            "COUNT_ANCESTRY",
        )
        n = len(set(data.units))
        rows = len(data.observations)
        kind = "paired" if rows == 2 * n else "independent"
        require(
            kind in allowed
            and rows == (2 * n if kind == "paired" else n)
            and len(set(data.blocks)) == n
            and limits["minimum_units"] <= n <= limits["maximum_units"]
            and limits["minimum_df"] <= data.residual_df == rows - data.rank
            and 0 < data.condition <= limits["maximum_condition"],
            "UNSUPPORTED_DESIGN",
        )


def _schema(wire: Builder, name: str) -> str:
    return wire.add(
        "FormatSchema",
        name=name,
        version="1",
        kind="json",
        definition=wire.raw(canonical(["expression/1", name])),
        columns=[],
    )


def _code(wire: Builder, method: Method, handler: str) -> tuple[str, str]:
    root = Path(__file__).resolve().parent
    # T07 matrix diagnostics and the legacy solver live outside the T11 subpackages.
    bio = root.parent
    files = [
        Path(__file__).resolve(),
        root / "__init__.py",
        bio / "__init__.py",
        bio / "design.py",
        bio / "storage.py",
        bio / "kernels/__init__.py",
        bio / "kernels/nb_irls.py",
    ]
    for folder in (
        root / "bulk",
        root / "pseudobulk",
        root / "fisher",
        bio / "estimands",
        bio / "estimands/design",
        bio / "measurement_v3",
    ):
        files.extend(sorted(folder.glob("*.py")))
    hashes = [[f.relative_to(bio).as_posix(), sha256(f.read_bytes()).hexdigest()] for f in files]
    code = wire.artifact("expression-sources", canonical(hashes))
    adapter = wire.artifact("expression-adapter", canonical([method.value, code]))
    implementation = wire.add(
        "Implementation",
        code=code,
        adapter=adapter,
        handler=digest_key(handler),
        native_dependencies=[],
        reference_data=[],
    )
    return adapter, implementation


def _requirements(wire: Builder, impl: str, sharp: bool) -> tuple[str, str, str, str]:
    def rule(name: str) -> str:
        return wire.add(
            "Rule",
            algorithm=impl,
            parameters=wire.parameters({}),
            outcome_access="blind",
            justification=wire.definition(name, name),
        )

    assumptions = ["verified independent units", "fixed inclusion and measurement"]
    if sharp:
        assumptions.extend(["paired flip", "no interference", "partial-null invariance"])
    else:
        assumptions.extend(["fixed exposures", "NB2 log link", "two-sided Wald"])
    terms = wire.add("Assumptions", required=sorted(wire.definition(x, x) for x in assumptions))
    measurement = wire.add(
        "MeasurementRequirements",
        count_only=True,
        kinds=["raw_integer_counts"]
        if sharp
        else ["count_preserving_aggregate", "raw_integer_counts"],
        evidence=["SOURCE_ATTESTED"] if sharp else ["SOURCE_ATTESTED", "VERIFIED_DERIVATION"],
    )
    regimes = wire.add(
        "DesignRegimes",
        minimum_units=2,
        maximum_units=16 if sharp else 256,
        maximum_condition=1000,
        minimum_df=1,
        nuisance=rule("paired" if sharp else "declared batch"),
        filtering=rule("none" if sharp else "fixed mask"),
        normalization=rule("none" if sharp else "fixed exposure"),
    )
    predicate = wire.add(
        "EligibilityPredicate",
        sources=["software_fixture"],
        designs=wire.add(
            "SupportedDesigns", kinds=["paired"] if sharp else ["independent", "paired"]
        ),
        regimes=regimes,
        measurements=measurement,
        assumptions=terms,
    )
    policy = wire.add(
        "DiagnosticPolicy",
        rules=[
            dict(
                probe="measurement",
                trigger=rule("always"),
                criterion=rule("reconcile raw membership and design"),
                exclusions=rule("none"),
            )
        ],
    )
    return terms, measurement, predicate, policy


def register(codec: Codec, method: Method, *, environment: str, handler: str) -> Registration:
    """Bind host-supplied T00 environment and fixed handler references to this source tree."""
    require(type(method) is Method, "INVALID_PROCEDURE")
    wire = Builder(codec)
    sharp = method is Method.FISHER
    adapter, impl = _code(wire, method, handler)
    terms, measurement, predicate, policy = _requirements(wire, impl, sharp)
    output = wire.add(
        "OutputContract",
        port="features",
        schema=_schema(wire, "FeatureResult"),
        measurement=None,
        derivation=wire.add(
            "DerivationRule",
            transformations=[],
            allowed_sources=["software_fixture"],
            measurement=None,
        ),
    )
    body = dict(
        method_id=method.value,
        method_version="1",
        upstream_identity={
            Method.PYDESEQ: "PyDESeq2 0.5.4 gene-wise Cox-Reid / Wald z",
            Method.LEGACY: "DevHarness V2 dense NB IRLS, corrected moments / Wald F",
            Method.FISHER: "exact paired difference, disabled",
        }[method],
        adapter_digest=adapter,
        implementation_digest=impl,
        environment_digest=digest_key(environment),
        supported_assays=["rna"],
        measurement_requirements=measurement,
        design_requirements=predicate,
        input_contracts=[_schema(wire, "design.inputs"), _schema(wire, "measurement.fixture")],
        output_contracts=[output],
        statistical_assumptions=terms,
        failure_conditions=wire.add("FailurePolicy", codes=["INVALID_RESULT"], action="abstain"),
        diagnostic_requirements=policy,
    )
    identity = wire.add("MethodIdentity", **body)
    manifest = wire.add("MethodManifest", **body, qualification_manifests=[])
    return Registration(wire.records[identity], wire.records[manifest], wire.freeze())
