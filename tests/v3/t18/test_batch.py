from hashlib import sha256
from pathlib import Path

import pytest
from devharness.runtime.backends.tes import MockProvider

from devharness.custody.v3.codec import Refusal

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..t02.test_paths import key
from .fixtures import Rig


def test_approved_local_winner(tmp_path: Path) -> None:
    mock = MockProvider()
    lab = Rig(tmp_path, mock)
    t = lab.lease()
    assert lab.batch.preflight(t).payload["eligible"]
    reply = lab.batch.submit(t, uid(501))
    assert reply.name == "ProviderResponse" and reply.payload["status"] == "accepted"
    assert lab.batch.submit(t, uid(501)) == reply
    assert mock.transfers == mock.submissions == 1
    provider_id = reply.payload["provider_task_id"]
    assert lab.batch.retrieve_checkpoint(provider_id).payload["checkpoint"] is None
    assert lab.batch.inspect(provider_id).payload["status"] == "succeeded"
    commit = lab.finish(t, provider_id)
    assert lab.store.winner(t.task, 1) == (
        t.attempt,
        lab.service.status(t.task).winner,
        lab.store.prefix().execution,
        "ANCHORED",
        commit,
    )
    assert lab.service.status(t.task).output == sha256(b"\x01").hexdigest()
    assert lab.batch.balance() == (1, 0)


def test_a29_lost_ack_cancel_and_delayed_invoice(tmp_path: Path) -> None:
    mock = MockProvider(lost_ack=True, duration=30, delay_cancel=True, delay_bill=True)
    lab = Rig(tmp_path, mock)
    t = lab.lease()
    reply = lab.batch.submit(t, uid(501))
    assert reply.payload["status"] == "unknown" and not reply.payload["provider_task_id"]
    assert lab.service.status(t.task).state == "NEEDS_RECONCILIATION"
    assert lab.batch.balance() == (0, 180)
    with pytest.raises(Refusal):
        lab.batch.submit(t, uid(502))
    resumed = Rig(tmp_path, mock, retained=lab.store.prefix(), now=STAMP, takeover=True)
    seen = resumed.batch.reconcile(reply.payload["intent"])
    identity = seen.payload["provider_task_id"]
    assert identity and seen.payload["status"] == "running"
    assert resumed.batch.cancel(identity).payload["termination"] == "pending"
    mock.delay_cancel = False
    assert resumed.batch.cancel(identity).payload["status"] == "cancelled"
    assert resumed.batch.verify_cleanup(identity).payload["billing"] == "pending"
    with pytest.raises(Refusal, match="TERMINATION_UNVERIFIED"):
        resumed.service.settle(t.task, t.attempt, "cancelled", key("cancelled"))
    assert resumed.batch.balance() == (0, 180)
    mock.delay_bill = False
    resumed.batch.verify_cleanup(identity)
    assert resumed.batch.balance() == (1, 0)
    job = resumed.service.settle(t.task, t.attempt, "cancelled", key("cancelled"))
    assert job.state == "CANCELLED" and not job.reserved and mock.submissions == 1
    assert resumed.store.winner(t.task, 1) is None


def test_a17_no_hard_cap_no_submission(tmp_path: Path) -> None:
    mock = MockProvider(hard_cap="unknown")
    lab = Rig(tmp_path, mock)
    with pytest.raises(Refusal, match="PROVIDER_UNQUALIFIED"):
        lab.batch.admit(uid(500), 0)
    assert mock.transfers == mock.submissions == lab.service.revision == 0
