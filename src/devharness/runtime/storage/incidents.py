"""Host-only operational history. These entries confer no measurement authority."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from devharness.bio.measurement_v3.errors import Failure, operational
from devharness.bio.measurement_v3.model import Frozen
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store

INCIDENTS = "measurement.incidents.v1"
type Phase = Literal["resolve", "stage", "inspect", "retain", "commit"]


class Incident(Frozen):
    version: Literal["measurement.incident/1"] = "measurement.incident/1"
    manifest: str
    phase: Phase
    failure: Failure
    proposed_revision: int | None
    proposed_receipt: str | None
    clinical_release_allowed: Literal[False] = False


@dataclass
class Progress:
    phase: Phase = "resolve"
    revision: int | None = None
    receipt: str | None = None


@contextmanager
def monitor(store: Store, actor: str, manifest: str) -> Iterator[Progress]:
    """Keep the original exception and a bounded reconciliation key, never parser text."""
    state = Progress()
    try:
        yield state
    except BaseException as exc:
        failure = operational(exc)
        if isinstance(exc, Refusal) and failure is None:
            raise
        incident = Incident(
            manifest=manifest,
            phase=state.phase,
            failure=failure or "failed",
            proposed_revision=state.revision,
            proposed_receipt=state.receipt,
        )
        try:
            revision, _ = store.domain_read(INCIDENTS)
            store.domain_compare_exchange(actor, INCIDENTS, revision, incident.encode())
        except Exception as journal_error:
            # The same outage may also prevent journaling. Tell the trusted host explicitly.
            exc.add_note(
                f"Incident write unconfirmed ({type(journal_error).__name__}): "
                + incident.encode().decode()
            )
        raise
