"""Refusals and accounting checked against independently specified fixture expectations."""

import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from devharness.custody.v3.codec import Codec, Refusal
from devharness.runtime.backends.tes import Batch, MockProvider, Permit
from devharness.runtime.backends.tes.journal import STREAM
from devharness.runtime.resources.budget import Host, Reservations
from devharness.runtime.workflows.template import plus

from ..contracts.codec import canonical
from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP, validate_envelope
from ..custody.test_codec import CONTEXT, PIN
from ..t02.test_paths import key
from .fixtures import Rig, Single


@pytest.mark.parametrize(
    "field", ["destination", "dataset", "operation", "transfer", "profile", "ceiling", "expires_at"]
)
def test_signed_but_wrong_scope(tmp_path: Path, field: str) -> None:
    class Wrong(Single):
        override = {field: {"destination": "other", "expires_at": STAMP}.get(field, "f" * 64)}

    lab = Rig(tmp_path, MockProvider(), scenario=Wrong)
    with pytest.raises(Refusal, match="SCOPE_CHANGED|EXPIRED|BUDGET_EXCEEDED"):
        lab.batch.admit(uid(500), 0)
    assert lab.service.revision == lab.provider.transfers == lab.provider.submissions == 0


@pytest.mark.parametrize("unsupported", ["isolation", "cleanup", "retention", "hard_cap"])
def test_capability_drift_before_submit(tmp_path: Path, unsupported: str) -> None:
    mock = MockProvider()
    lab = Rig(tmp_path, mock)
    t = lab.lease()
    assert lab.batch.describe_capabilities().payload == dict(
        provider="memory-fixture",
        protocol="devharness.tes.mock/1",
        idempotency="no",
        checkpoints="no",
        isolation="offline",
        retention="yes",
        hard_cap="yes",
        cleanup="yes",
    )
    setattr(mock, unsupported, "unknown")
    with pytest.raises(Refusal, match="PROVIDER_UNQUALIFIED"):
        lab.batch.submit(t, uid(501))
    assert lab.store.domain_read(STREAM) == (0, None)
    assert mock.transfers == mock.submissions == 0 and not Reservations(lab.store).active()


@pytest.mark.parametrize("operation", ["preflight", "submit"])
def test_separate_t03_decisions(tmp_path: Path, operation: str) -> None:
    lab = Rig(tmp_path, MockProvider())
    t = lab.lease()
    lab.denied.add(lab.authority.subject(operation))
    if operation == "submit":
        assert lab.batch.preflight(t).payload["eligible"]
    with pytest.raises(Refusal, match="FORBIDDEN"):
        lab.batch.submit(t, uid(501))
    assert lab.provider.transfers == lab.provider.submissions == 0


def test_invalid_operator_signature(tmp_path: Path) -> None:
    class Forged(Single):
        def sign(self) -> set[str]:
            signed = super().sign()
            obj = json.loads(self.permit.approval)
            obj["payload"]["signature"] = "01" * 64
            self.permit = self.permit.model_copy(update=dict(approval=canonical(obj).decode()))
            return signed

    lab = Rig(tmp_path, MockProvider(), scenario=Forged)
    with pytest.raises(Refusal, match="INVALID_SIGNATURE"):
        lab.batch.admit(uid(500), 0)
    assert lab.service.revision == lab.provider.transfers == 0


def test_capacity_and_study_limit(tmp_path: Path) -> None:
    class Small(Single):
        limit = 179

    for i, (scenario, host) in enumerate(((Single, Host(memory=512 * 2**20)), (Small, Host()))):
        path = tmp_path / str(i)
        path.mkdir()
        lab = Rig(path, MockProvider(), scenario=scenario, host=host)
        with pytest.raises(Refusal, match="BUDGET_EXCEEDED"):
            lab.batch.admit(uid(500), 0)
        assert lab.service.revision == lab.provider.transfers == lab.provider.submissions == 0


def test_budget_survives_retry_and_restart(tmp_path: Path) -> None:
    class Limited(Single):
        limit = 180

    mock = MockProvider(failure=True)
    lab = Rig(tmp_path, mock, scenario=Limited)
    t = lab.lease()
    identity = lab.batch.submit(t, uid(501)).payload["provider_task_id"]
    assert lab.batch.inspect(identity).payload["status"] == "failed"
    lab.batch.verify_cleanup(identity)
    lab.service.settle(t.task, t.attempt, "transient", key("transient"))
    resumed = Rig(tmp_path, mock, scenario=Limited, retained=lab.store.prefix(), now=plus(STAMP, 2))
    again = resumed.lease()
    with pytest.raises(Refusal, match="BUDGET_EXCEEDED"):
        resumed.batch.submit(again, uid(502))
    assert resumed.batch.balance() == (1, 0) and mock.submissions == 1


@pytest.mark.parametrize(
    "fault",
    [
        "duplicate_job",
        "conflicting_response",
        "duplicate_invoice",
        "invoice_delta",
        "currency",
        "wrong_environment",
    ],
)
def test_dispute_cannot_be_erased(tmp_path: Path, fault: str) -> None:
    mock = MockProvider()
    setattr(mock, fault, {"invoice_delta": 1, "currency": "USD"}.get(fault, True))
    lab = Rig(tmp_path, mock)
    t = lab.lease()
    reply = lab.batch.submit(t, uid(501))
    identity = reply.payload["provider_task_id"]
    with pytest.raises(Refusal, match="CHARGE_UNVERIFIED|INTENT_CONFLICT|INTENT_MISMATCH"):
        lab.batch.inspect(identity)
    assert lab.service.status(t.task).state == "NEEDS_RECONCILIATION"
    setattr(mock, fault, getattr(MockProvider(), fault))
    resumed = Rig(tmp_path, mock, retained=lab.store.prefix(), takeover=True)
    with pytest.raises(Refusal, match="RECONCILE_FIRST"):
        resumed.batch.verify_cleanup(identity)
    with pytest.raises(Refusal, match="TERMINATION_UNVERIFIED"):
        resumed.service.settle(t.task, t.attempt, "transient", key("transient"))
    assert resumed.batch.balance() == (0, 180) and Reservations(resumed.store).active()
    assert not resumed.store.winner(t.task, 1)


def test_a29_corrupt_download_and_accountable_failure(tmp_path: Path) -> None:
    mock = MockProvider(corrupt=True)
    lab = Rig(tmp_path, mock)
    t = lab.lease()
    identity = lab.batch.submit(t, uid(501)).payload["provider_task_id"]
    with pytest.raises(Refusal, match="INVALID_RESULT"):
        lab.batch.retrieve_outputs(identity, t)
    assert not lab.service.status(t.task).output and not lab.store.winner(t.task, 1)
    assert lab.batch.balance() == (0, 180)
    lab.batch.verify_cleanup(identity)
    job = lab.service.settle(t.task, t.attempt, "failed", key("failed"))
    assert job.state == "FAILED" and lab.batch.balance() == (1, 0)


def test_no_publication_without_bill(tmp_path: Path) -> None:
    lab = Rig(tmp_path, MockProvider(delay_bill=True))
    t = lab.lease()
    identity = lab.batch.submit(t, uid(501)).payload["provider_task_id"]
    lab.batch.retrieve_outputs(identity, t)
    lab.batch.verify_cleanup(identity)
    proposed = lab.request(t, 0)
    with pytest.raises(Refusal, match="CHARGE_UNVERIFIED"):
        lab.batch.publish(t, proposed, 1)
    with pytest.raises(Refusal, match="CHARGE_UNVERIFIED"):
        lab.service.publish(t, proposed, 1)
    assert not lab.store.winner(t.task, 1) and Reservations(lab.store).active()


def test_s01_every_route_checks_host_and_mode(tmp_path: Path) -> None:
    mock = MockProvider()
    lab = Rig(tmp_path, mock)
    t = lab.lease()
    before = lab.store.prefix()
    # Switch only the synthetic codec. No private data, domain or principal is loaded.
    lab.store.codec = Codec(replace(CONTEXT, workspace_mode="private_offline"), PIN)
    batch = lab.batch
    for call in (
        lambda: Batch(lab.service, lab.spec, mock),
        batch.describe_capabilities,
        lambda: batch.admit(uid(500), 0),
        lambda: batch.preflight(t),
        lambda: batch.submit(t, uid(501)),
        lambda: batch.inspect("probe"),
        lambda: batch.reconcile("probe"),
        lambda: batch.retrieve_checkpoint("probe"),
        lambda: batch.retrieve_outputs("probe", t),
        lambda: batch.cancel("probe"),
        lambda: batch.verify_cleanup("probe"),
        batch.balance,
        lambda: batch.intent(t.attempt),
        lambda: batch.withdraw("probe"),
        lambda: batch.accounting(t),
    ):
        with pytest.raises(Refusal, match="PRIVATE_DENIED"):
            call()
    assert before == lab.store.prefix() and mock.transfers == mock.submissions == 0


def test_s01_mixed_or_private_routes(tmp_path: Path) -> None:
    lab = Rig(tmp_path, MockProvider())
    for key_name in (
        "agent",
        "telemetry",
        "private",
        "network",
        "credential",
        "endpoint",
        "external_model",
        "remote_compute",
        "clinical_release_allowed",
    ):
        fields: dict[str, Any] = lab.permit.model_dump()
        fields[key_name] = True
        with pytest.raises(ValidationError):
            Permit.model_validate(fields)
    items = [json.loads(raw) for raw in lab.spec.records]
    for item in items:
        if "privacy_class" in item["payload"]:
            item["payload"]["privacy_class"] = "private"
    changed = lab.spec.model_copy(update={"records": tuple(canonical(i).decode() for i in items)})
    with pytest.raises(Refusal):
        Batch(lab.service, changed, lab.provider)
    assert lab.service.revision == lab.provider.transfers == 0


def test_t00_evidence_closure_and_actual_cost(tmp_path: Path) -> None:
    mock = MockProvider(duration=7)
    lab = Rig(tmp_path, mock)
    t = lab.lease()
    ack = lab.batch.submit(t, uid(501))
    lab.policy.now = plus(STAMP, 7)
    lab.finish(t, ack.payload["provider_task_id"])
    entries = [json.loads(raw) for _, _, raw in lab.store.domain_history(STREAM)]
    assert [x["action"] for x in entries] == [
        "reserve",
        "handoff",
        "ack",
        "observe",
        "verify",
        "meter",
        "stage",
        "observe",
        "close",
    ]
    assert all(row["clinical_release_allowed"] is False for row in entries)
    final = entries[-2]["reply"]
    reservation = json.loads(entries[-1]["final"])
    validate_envelope(reservation)
    assert reservation["payload"]["actual"] == json.loads(final["response"])["payload"]["usage"]
    assert reservation["payload"]["cleanup"] == "confirmed"
    actual = json.loads(final["usage"])
    for wire in [actual, json.loads(final["response"]), *map(json.loads, final["manifest"])]:
        validate_envelope(wire)
        assert wire["clinical_release_allowed"] is False
    assert final["invoices"] == [
        dict(
            number=mock.jobs[ack.payload["intent"]][0].number,
            intent=ack.payload["intent"],
            provider_task_id=ack.payload["provider_task_id"],
            amount=7,
            currency="XTS",
        )
    ]
    assert actual["payload"]["remote_cost_microunits"] == 7
    assert lab.batch.balance() == (7, 0)
    assert entries[0]["order"]["content"] == sha256(bytes(1)).hexdigest()
    assert entries[5]["local"]["output"] == sha256(bytes([1])).hexdigest()
    assert isinstance(lab.p, Single) and lab.p.measured
    assert lab.p.measured["remote_cost_microunits"] == 0


def test_a29_cleanup_requires_independent_confirmation_before_releasing_cost(
    tmp_path: Path,
) -> None:
    lab = Rig(tmp_path, MockProvider())
    ticket = lab.lease()
    identity = lab.batch.submit(ticket, uid(501)).payload["provider_task_id"]
    lab.batch.retrieve_outputs(identity, ticket)
    lab.confirmed = False
    with pytest.raises(Refusal, match="EVIDENCE_REQUIRED"):
        lab.batch.verify_cleanup(identity)
    assert Reservations(lab.store).active() and lab.batch.balance() == (0, 180)
    lab.confirmed = True
    lab.batch.verify_cleanup(identity)
    assert not Reservations(lab.store).active() and lab.batch.balance() == (1, 0)


def test_a29_no_disclosure_or_submission_after_revocation_but_allow_cleanup(tmp_path: Path) -> None:
    lab = Rig(tmp_path, MockProvider(duration=10))
    t = lab.lease()
    identity = lab.batch.submit(t, uid(501)).payload["provider_task_id"]
    lab.denied.add(lab.authority.subject("submit"))
    with pytest.raises(Refusal, match="FORBIDDEN"):
        lab.batch.retrieve_outputs(identity, t)
    lab.batch.cancel(identity)
    lab.batch.verify_cleanup(identity)
    assert lab.batch.balance() == (1, 0) and not lab.store.winner(t.task, 1)


def test_a29_provider_clock_cannot_shorten_tariff(tmp_path: Path) -> None:
    lab = Rig(tmp_path, MockProvider(duration=7))
    t = lab.lease()
    reply = lab.batch.submit(t, uid(501))
    lab.provider.jobs[reply.payload["intent"]][0].start = plus(STAMP, 6)
    lab.policy.now = plus(STAMP, 7)
    with pytest.raises(Refusal, match="INTENT_MISMATCH|CHARGE_UNVERIFIED"):
        lab.batch.inspect(reply.payload["provider_task_id"])
    assert lab.batch.balance() == (0, 180)


def test_a29_uncertain_worker_never_bypasses_cleanup(tmp_path: Path) -> None:
    provider = MockProvider(duration=179, delay_cancel=True, delay_lookup=True, lost_ack=True)
    lab = Rig(tmp_path, provider)
    t = lab.lease()
    intent = lab.batch.submit(t, uid(501)).payload["intent"]
    assert lab.batch.reconcile(intent).payload["status"] == "unknown"
    provider.delay_lookup = False
    identity = lab.batch.reconcile(intent).payload["provider_task_id"]
    lab.batch.cancel(identity)
    lab.policy.now = plus(STAMP, 100)
    assert lab.batch.verify_cleanup(identity).payload["termination"] == "pending"
    assert lab.batch.balance() == (0, 180) and Reservations(lab.store).active()
    with pytest.raises(Refusal, match="TERMINATION_UNVERIFIED"):
        lab.service.settle(t.task, t.attempt, "cancelled", key("cancelled"))
    assert lab.service.status(t.task).state == "CANCEL_REQUESTED"


def test_a17_overrun_stops_at_hard_cap(tmp_path: Path) -> None:
    lab = Rig(tmp_path, MockProvider(duration=500))
    t = lab.lease()
    identity = lab.batch.submit(t, uid(501)).payload["provider_task_id"]
    lab.policy.now = plus(STAMP, 181)
    assert lab.batch.inspect(identity).payload["status"] == "failed"
    lab.batch.verify_cleanup(identity)
    assert lab.batch.balance() == (180, 0)
    assert not lab.store.winner(t.task, 1)


def test_wrong_output_with_matching_provider_hash(tmp_path: Path) -> None:
    mock = MockProvider()
    lab = Rig(tmp_path, mock)
    t = lab.lease()
    ack = lab.batch.submit(t, uid(501))
    work = mock.jobs[ack.payload["intent"]][0]
    work.result = b"\x02"
    # Rehash all incoming edges, in dependency order. The download and metadata now agree.
    rewritten: dict[str, str] = {}
    rows = []
    for row in work.manifest:
        raw = row.raw.decode().replace(sha256(b"\x01").hexdigest(), sha256(b"\x02").hexdigest())
        for old, new in rewritten.items():
            raw = raw.replace(old, new)
        updated = lab.store.codec.decode(raw.encode())
        rewritten[row.digest] = updated.digest
        rows.append(updated)
    work.manifest = tuple(rows)
    with pytest.raises(Refusal, match="INVALID_RESULT"):
        lab.batch.retrieve_outputs(work.identity, t)
    assert not lab.service.status(t.task).output and not lab.store.winner(t.task, 1)
