"""Rebuild the published synthetic byte corpus. Never generate live keys this way."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .codec import UNSIGNED, Record, canonical, digest, envelope, message

PATH = Path(__file__).resolve().parents[3] / "contracts" / "v3" / "vectors.json"

# Expected strings are literal, not derived from either encoder.
JCS = [
    ('{"b":1,"a":-0,"🦋":1.0,"�":"€"}', '{"a":0,"b":1,"🦋":1,"�":"€"}'),
    (r'["\u000f","\u0008","\u000a","\/","\\","\""]', r'["\u000f","\b","\n","/","\\","\""]'),
    ("[333333333.33333329,1E30,4.50,2e-3,1e-27]", "[333333333.3333333,1e+30,4.5,0.002,1e-27]"),
    ("[1e-6,1e-7,1e20,1e21,5e-324]", "[0.000001,1e-7,100000000000000000000,1e+21,5e-324]"),
    ("[-5e-324,1.7976931348623157e+308]", "[-5e-324,1.7976931348623157e+308]"),
    ("[9007199254740991,null,true,false]", "[9007199254740991,null,true,false]"),
    ('{"x":1.2345678901234567,"x0":"é"}', '{"x":1.2345678901234567,"x0":"é"}'),
]


def uid(number: int) -> str:
    return f"00000000-0000-4000-8000-{number:012d}"


def stub(field: str) -> str:
    """External edge of a partial hash graph. No underlying evidence is asserted."""
    return sha256(f"T00 fixture {field}".encode()).hexdigest()


def refs(fields: str) -> Record:
    return {f: stub(f) for f in fields.split()}


class Corpus:
    def __init__(self) -> None:
        self.records: dict[str, Record] = {}
        self.signatures: dict[str, Record] = {}

    def add(self, label: str, name: str, payload: Record) -> str:
        assert label not in self.records
        wire = envelope(name, payload)
        value = digest(name, wire)
        self.records[label] = {
            "envelope": wire,
            "canonical": canonical(wire).decode(),
            "digest": value,
        }
        return value

    def sign(self, label: str, name: str, payload: Record) -> str:
        seed = sha256(f"unsafe public fixture {label}".encode()).digest()
        key = Ed25519PrivateKey.from_private_bytes(seed)
        key_label = label + "_key"
        key_id = self.add(
            key_label,
            "PublicKey",
            {
                "algorithm": "Ed25519",
                "key": key.public_key().public_bytes_raw().hex(),
            },
        )
        fields = payload | {"public_key_id": key_id}
        unsigned = label + "_unsigned"
        self.add(unsigned, UNSIGNED[name], fields)
        preimage = message(UNSIGNED[name], self.records[unsigned]["envelope"])
        self.signatures[label] = {
            "key": key_label,
            "unsigned": unsigned,
            "preimage_hex": preimage.hex(),
        }
        return self.add(label, name, fields | {"signature": key.sign(preimage).hex()})


def catalog(c: Corpus) -> tuple[str, str]:
    method = {
        "method_id": "fixture-fisher",
        "method_version": "0.0.1",
        "upstream_identity": "fixture",
        "supported_assays": ["synthetic"],
        "input_contracts": [stub("in")],
        "output_contracts": [stub("out")],
        **refs(
            "adapter_digest implementation_digest environment_digest measurement_requirements "
            "design_requirements statistical_assumptions failure_conditions diagnostic_requirements"
        ),
    }
    identity = c.add("identity", "MethodIdentity", method)
    q = {
        "method_digest": identity,
        **refs(
            "environment_digest eligibility_predicate supported_designs measurement_classes "
            "design_regimes assumption_manifest simulation_protocol independent_oracle "
            "heldout_evaluation_digest numerical_tolerance statistical_bounds failure_analysis "
            "authorized_claim_classes"
        ),
    }
    unsigned = c.add("qualification_unsigned", "UnsignedQualification", q)
    assessments = [
        c.sign(
            f"assessor{i}",
            "AssessorSignature",
            {"qualification_digest": unsigned, "actor_id": uid(40 + i), "role": "assessor"},
        )
        for i in (1, 2)
    ]
    result = c.add(
        "qualification", "QualificationManifest", q | {"assessor_signatures": sorted(assessments)}
    )
    c.add("method", "MethodManifest", method | {"qualification_manifests": [result]})
    return identity, result


def blinded_design(c: Corpus) -> tuple[str, str, str]:
    # A different experiment from the descriptive example. The keys carry no arm label.
    roster = [
        ("K11", "K07"),
        ("K12", "K03"),
        ("K02", "K15"),
        ("K04", "K09"),
        ("K14", "K13"),
        ("K06", "K16"),
        ("K08", "K05"),
        ("K10", "K01"),
    ]
    pairs = [dict(unit=f"P{i + 1}", first=a, second=b) for i, (a, b) in enumerate(roster)]
    units = c.add("unit_axis", "Axis", {"keys": [p["unit"] for p in pairs]})
    axis = c.add("library_axis", "Axis", {"keys": [key for pair in roster for key in pair]})
    ordered = []
    for i, key in enumerate(k for pair in roster for k in pair):
        unit = pairs[i // 2]["unit"]
        row = dict(
            observation_id=key,
            sample_id=key,
            library_id=key,
            aliquot_id=None,
            specimen_id=unit,
            biological_unit_id=unit,
            relatedness_block_id=unit,
            collection_time=None,
            batch_id=None,
            tissue=None,
            section_id=None,
            coordinate_frame_id=None,
            identity_evidence=stub("blind-id-" + key),
        )
        ordered.append(c.add(f"blind{i}", "BlindedObservation", row))
    blind = c.add(
        "blind",
        "BlindedObservationMap",
        dict(axis=axis, observations=ordered, permutation=list(range(16))),
    )
    pairing = c.add("roster", "PairingMap", {"pairs": pairs})
    law = c.add(
        "law",
        "AssignmentLaw",
        dict(
            kind="paired_flip",
            arms=["control", "active"],
            pairing_map=pairing,
            units=units,
            blocks=stub("relatedness_map"),
            **refs("support masses mechanism randomization"),
        ),
    )
    cohort = c.add(
        "cohort",
        "Cohort",
        dict(
            id=uid(101),
            revision=1,
            observations=blind,
            independent_unit_definition="paired unit",
            assignment_mechanism=law,
            prior_exposure_status="known",
            **refs("unit_membership relatedness_map overlap_evidence partition_manifest"),
        ),
    )
    return law, blind, cohort


def source_proof(c: Corpus) -> None:
    statement = c.add(
        "source",
        "SourceAttestation",
        dict(
            source=stub("curator_record"),
            object=stub("raw_object"),
            assay="fixture",
            layer="counts",
            kind="raw_integer_counts",
        ),
    )
    attestation = c.sign(
        "curator", "Attestation", dict(actor_id=uid(201), purpose="source", subject=statement)
    )
    proof = c.add(
        "source_proof", "SignedSource", dict(statement=statement, attestation=attestation)
    )
    c.add(
        "raw_measurement",
        "Measurement",
        dict(
            assay="fixture",
            layer="counts",
            unit="molecules",
            kind="raw_integer_counts",
            evidence="SOURCE_ATTESTED",
            source_attestation=proof,
            transformation=None,
            parent_measurements=[],
            membership_proof=None,
            numerical_audit=stub("audit"),
            declared_scale=None,
        ),
    )


def authorization(c: Corpus, previous: str) -> tuple[str, str]:
    method, qualification = catalog(c)
    law, blind, cohort = blinded_design(c)
    opening = c.add(
        "opening",
        "AssignmentOpening",
        {
            "intent_id": uid(10),
            "partition_id": uid(11),
            "assignment_law": law,
            "assignment": sha256(b"\x02").hexdigest(),
            "secret": stub("unsafe public opening"),
        },
    )
    commitment = c.add("commitment", "AssignmentCommitment", {"commitment": opening})
    design = c.add(
        "design",
        "DesignTemplate",
        {
            "assignment_commitment": commitment,
            "cohort": cohort,
            "observation_mapping": blind,
            "assignment_law": law,
            **refs(
                "allowed_observations aggregation_rule inclusion_rule "
                "factor_encoding reference_levels formula_ast contrast_rule "
                "offset_rule normalization_rule filtering_rule nuisance_policy minimum_replication "
                "eligibility_constraints"
            ),
        },
    )
    fields = {
        "slot_id": uid(12),
        "hypothesis_count": 1,
        "correction": "holm",
        "assignment_law": law,
        **refs(
            "frozen_hypotheses feature_universe multiplier_dimensions "
            "validity_argument minimum_attainable_p"
        ),
    }
    definition = c.add("definition", "FamilyDefinition", fields)
    plan = c.add(
        "plan",
        "FrozenPlan",
        {
            "method": method,
            "design": design,
            "qualification_scope": qualification,
            "mode": "confirmatory",
            "implementation_snapshot": stub("implementation_digest"),
            "environment_snapshot": stub("environment_digest"),
            "testing_family": definition,
            "authorization_intent_id": uid(10),
            "revision": 1,
            **refs(
                "aim workflow estimand parameter_manifest required_diagnostics "
                "selection_protocol disclosure_policy approval_policy dependency_versions"
            ),
        },
    )
    family = c.add("family", "TestingFamily", fields | {"plan_digest": plan})
    approvals = [
        c.sign(
            label,
            "Approval",
            {
                "plan": plan,
                "scoped_revision": 1,
                "dependency_versions": stub("dependency_versions"),
                "authorized_intent_id": uid(10),
                "witnessed_prefix": previous,
                "actor_id": uid(20 + i),
                "role": role,
                "nonce": uid(30 + i),
                "expires_at": "2031-01-01T00:00:00.000000Z",
            },
        )
        for i, (label, role) in enumerate(
            [("author", "author"), ("reviewer", "independent_reviewer")]
        )
    ]
    intent = c.add(
        "intent",
        "SpendIntent",
        {
            "id": uid(10),
            "plan": plan,
            "slot_id": uid(12),
            "partition_id": uid(11),
            "purpose": "confirmation",
            "family": family,
            "approvals": sorted(approvals),
            **refs("recipient dependency_versions"),
        },
    )
    return plan, intent


def cursor(c: Corpus, head: str) -> None:
    query = c.add(
        "cursor_query",
        "ArtifactQuery",
        dict(
            artifact=stub("result"),
            filter=stub("filter"),
            order="ascending",
            limit=100,
            cursor=None,
            branch_id=uid(50),
        ),
    )
    scope = c.add(
        "cursor_scope",
        "QueryScope",
        dict(verb="artifact_query", study_id=uid(52), branch_id=uid(50), query=query),
    )
    body = c.add(
        "cursor_body",
        "CursorBody",
        {
            "principal_id": uid(20),
            "revision": 2,
            "filter": stub("filter"),
            "order": "ascending",
            "tie_key": "item42",
            "scope": scope,
            "event_prefix": head,
            "expires_at": "2030-01-01T00:05:00.000000Z",
        },
    )
    grant = c.sign(
        "cursor_grant",
        "Attestation",
        {
            "purpose": "cursor",
            "subject": body,
            "actor_id": uid(90),
        },
    )
    c.add("cursor", "Cursor", {"body": body, "signature": grant})


def history(c: Corpus) -> None:
    previous = c.add("witness_genesis", "Genesis", {"kind": "witness"})
    plan, intent = authorization(c, previous)
    request = {
        "plan": plan,
        "branch_id": uid(50),
        "checkpoint": stub("cut"),
        "parent_publication": None,
    }
    payload = c.add("submit", "WorkflowSubmit", request)
    swap = c.add("swap", "WorkflowSubmit", request | {"branch_id": uid(55)})
    cmd = {
        "principal_id": uid(20),
        "scope_id": uid(51),
        "study_id": uid(52),
        "idempotency_key": uid(53),
        "expected_revision": 1,
        "verb": "workflow_submit",
        "payload": payload,
    }
    c.add("conflict", "Command", cmd | {"payload": swap})
    head = c.add("events_genesis", "Genesis", {"kind": "events"})
    for seq, suffix in enumerate(("", "2"), 1):
        command = c.add(
            "command" + suffix,
            "Command",
            cmd
            | {
                "idempotency_key": uid(52 + seq),
                "expected_revision": seq,
            },
        )
        head = c.add(
            "event" + suffix,
            "Event",
            {
                "event_id": uid(60 + seq),
                "domain_sequence": seq,
                "previous_event_sha256": head,
                "command_sha256": command,
                "actor_id": uid(20),
                "study_id": uid(52),
                "entity_id": uid(70 + seq),
                "entity_revision": 1,
                "event_kind": "task_admitted",
                "payload": stub("event" + suffix),
                "created_at": f"2030-01-01T00:00:0{seq}.000000Z",
            },
        )
    cursor(c, head)
    append = c.add(
        "append",
        "WitnessAppend",
        {
            "intent_id": uid(10),
            "expected_previous_digest": previous,
            "domain_sequence": 1,
            "event_history_digest": head,
            "intent_digest": intent,
            **refs("execution_root_digest exposure_registry_digest decision_budget_digest"),
        },
    )
    c.sign("witness", "WitnessReceipt", {"append_digest": append})
    prefix = c.add(
        "prefix",
        "MigrationPrefix",
        {
            "event_count": 2,
            "event_head": head,
            "execution_root": stub("execution_root_digest"),
            "inventory": stub("artifact_inventory_digest"),
        },
    )
    receipt = c.add(
        "migration",
        "MigrationReceipt",
        {
            "source_workspace_id": uid(80),
            "source_ledger_id": "ledger::v2",
            "source_schema": "devharness.ledger/2",
            "source_event_count": 3,
            "source_dag_node_count": 2,
            "external_anchor_status": "verified",
            "missing_dependencies": [],
            "exposure_status": "unknown",
            "destination_root": prefix,
            **refs(
                "source_policy_sha256 source_event_head source_dag_root artifact_inventory_digest "
                "importer_digest identifier_map signature_verification"
            ),
        },
    )

    stamp = c.sign(
        "import_verifier",
        "Attestation",
        dict(purpose="migration", actor_id=uid(202), subject=receipt),
    )
    c.add("signed_migration", "SignedMigration", dict(receipt=receipt, attestation=stamp))


def build() -> Record:
    c = Corpus()
    history(c)
    source_proof(c)
    raw = b"\x00\xff\x02raw\n"
    return {
        "notice": "Synthetic byte fixtures only. Opening, assignment and keys are public.",
        "raw": {"hex": raw.hex(), "sha256": sha256(raw).hexdigest()},
        "jcs": [{"json": original, "canonical": encoded} for original, encoded in JCS],
        "records": c.records,
        "signatures": c.signatures,
    }


if __name__ == "__main__":
    PATH.write_text(json.dumps(build(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
