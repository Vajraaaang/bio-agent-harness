"""Explicit ownership transfer. Unknown effects never authorize another execution."""

from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.scheduling.model import ACTIVE, STREAM, Change, Submission
from devharness.runtime.scheduling.service import Evidence, Scheduler
from devharness.runtime.workflows.template import check_port


def recover(coordinator: Coordinator, evidence: Evidence, expected_epoch: int) -> Scheduler:
    store = coordinator.store
    store.takeover(check_port(store).principal.actor, expected_epoch)
    scheduler = Scheduler(coordinator, evidence, epoch=expected_epoch + 1)
    for _, _, raw in store.domain_history(STREAM):
        item = Change.model_validate_json(raw).item
        if isinstance(item, Submission):
            for task in item.tasks:
                job = scheduler.status(task)
                if job.state in ACTIVE and job.attempt and job.attempt.epoch <= expected_epoch:
                    scheduler.interrupt(task)
    return scheduler
