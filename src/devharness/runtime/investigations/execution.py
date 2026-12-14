"""One-shot protected *fixture* reconstruction with a synchronous non-analytical worker."""

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from secrets import token_bytes
from typing import Protocol
from uuid import uuid4

from devharness.bio.estimands.design.blind import BlindSnapshot, checked
from devharness.bio.estimands.design.opened import Consumed, realize_fixture
from devharness.custody.v3.authority.witness import receipt
from devharness.custody.v3.checkpoints.model import Asset, Edge, Extend
from devharness.custody.v3.codec import Fields, Record, require
from devharness.runtime.workflows.template import plus

from .approval import Approval, Permission, Trial, Validated, active
from .history import History, Snapshot
from .invocation import Job, Result, invocation, resolve, winner


class Vault(Protocol):
    def open_fixture(self, consumption: Record) -> Consumed:
        """Restricted T06 observation from current independent host custody, once only."""
        ...


@dataclass(frozen=True, slots=True, repr=False)
class Opened:
    case: Validated
    observation: Consumed

    def blind(self, key: str) -> BlindSnapshot | None:
        return self.case.trial.source.blind(key)

    def consumed(self, freeze: str) -> Consumed | None:
        return self.observation if freeze == self.case.pre.digest else None


class Transient(Exception):
    """Infrastructure interruption. A separately authorized termination check is mandatory."""


class Execution:
    def __init__(self, history: History):
        self.history = history
        self.codec = history.codec
        self.approval = Approval(history)

    def check(
        self, snap: Snapshot, case: Validated, state: Fields, step: str
    ) -> tuple[Permission, Record]:
        h = self.history
        require(
            state["phase"] in ("LOCAL_COMMIT", "ACCESS_AUTHORIZED", "ACCESS_CONSUMED")
            and state["slot_state"] == "spent"
            and state["partition_state"] == "CONSUMED",
            "SPEND_REQUIRED",
        )
        inputs = resolve(self.codec, case, state, step)
        h.online(snap)
        signed = receipt(
            h.port.trust,
            checked(self.codec, "WitnessAppend", state["request"].encode()),
            state["receipt"].encode(),
            h.port.clock(),
        )
        # The debit is an ancestor, not necessarily the tip. Every intervening
        # ordinal must have separate verified disjoint evidence (History.online).
        commit = checked(self.codec, "LocalCommit", state["commit"].encode())
        ordinal = commit.payload["sequence"]
        successors = {
            self.codec.decode(row["append"].encode()).payload["domain_sequence"]
            for row in snap.state["extensions"]
        }
        require(
            ordinal <= snap.state["ordinal"]
            and commit.payload["receipt"] == signed.digest == snap.state["chain"][ordinal]
            and commit.payload["intent"] == self.codec.decode(state["intent"].encode()).digest
            and set(range(ordinal + 1, snap.state["ordinal"] + 1)) <= successors,
            "PREFIX_DIVERGENCE",
        )
        permission = self.approval.live(
            snap, case, tuple(i.artifact for i in inputs if i.publication)
        )
        item = invocation(self.codec, case, step, inputs, permission)
        # Renewal refreshes the independent use proof, never the original computation.
        # Preserve the initial Invocation and retain the new proof on the attempt.
        pinned = state.get("authorized_request") if not state["winners"] else None
        if state["attempts"] and state["attempts"][-1]["step"] == step:
            pinned = state["attempts"][-1]["invocation"]
        if pinned:
            original = checked(self.codec, "Invocation", pinned.encode())
            require(
                item.payload == original.payload | {"eligibility_proof": permission.proof.digest},
                "RETRY_DEVIATION",
            )
            item = original
        h.allow("invocation", item.digest)
        return permission, item

    def attempt(self, state: Fields, case: Validated, item: Record) -> Record:
        h = self.history
        now = h.port.clock()
        attempts = [a for a in state["attempts"] if a["step"] == item.payload["workflow_step_id"]]
        if attempts:
            last = attempts[-1]
            require(
                last["outcome"] == "transient" and last["invocation"] == item.raw.decode(),
                "NOT_RETRYABLE",
            )
            require(len(attempts) == 1, "RETRY_EXHAUSTED")
            require(last["retry_at"] <= now, "RETRY_TOO_EARLY")
            task = last["task"]
        else:
            task = str(uuid4())
        return self.codec.make(
            "Attempt",
            dict(
                id=str(uuid4()),
                task_id=task,
                task_revision=case.trial.scope.revision,
                attempt_number=len(attempts) + 1,
                coordinator_epoch=h.store.epoch(),
                task_generation=len(attempts) + 1,
                worker_id=case.trial.scope.worker,
                lease_token_digest=sha256(token_bytes(32)).hexdigest(),
                lease_expires_at=plus(now, 90),
                backend="local",
                provider_task_id=None,
                started_at=now,
                ended_at=None,
                outcome=None,
                resource_usage=None,
                failure_record=None,
            ),
        )

    def begin(self, snap: Snapshot, case: Validated, state: Fields, step: str) -> Job:
        h = self.history
        permission, item = self.check(snap, case, state, step)
        if state["phase"] == "LOCAL_COMMIT":
            state.update(
                phase="ACCESS_AUTHORIZED",
                authorized_invocation=item.digest,
                authorized_request=item.raw.decode(),
                original_proof=permission.proof.raw.decode(),
            )
            h.save(snap, "ACCESS_AUTHORIZED", cut=permission.cut, guard=permission.guard)
            permission, item = self.check(snap, case, state, step)
        attempt = self.attempt(state, case, item)
        if state["phase"] == "ACCESS_AUTHORIZED":
            require(state["authorized_invocation"] == item.digest, "RETRY_DEVIATION")
            consumption = self.codec.make(
                "Consumption",
                dict(
                    intent=self.codec.decode(state["intent"].encode()).digest,
                    commit=self.codec.decode(state["commit"].encode()).digest,
                    invocation=item.digest,
                    slot_id=state["slot"],
                    partition_id=state["partition"],
                ),
            )
            state.update(phase="ACCESS_CONSUMED", consumption=consumption.raw.decode())
        state["attempts"].append(
            dict(
                step=step,
                task=attempt.payload["task_id"],
                attempt=attempt.raw.decode(),
                invocation=item.raw.decode(),
                proof=permission.proof.raw.decode(),
                outcome=None,
            )
        )
        h.save(
            snap,
            "ACCESS_CONSUMED" if len(state["attempts"]) == 1 else "ATTEMPT",
            cut=permission.cut,
            guard=permission.guard,
        )
        return Job(
            item,
            attempt,
            resolve(self.codec, case, state, step),
            case.trial.image,
            tuple((p.unit, p.first, p.second) for p in case.pre.snapshot.enrollment.pairs.pairs),
        )

    def guard(self, job: Job, permission: Permission) -> bool:
        h = self.history
        h.allow("lease", job.attempt.digest)
        return permission.validate(job.attempt)

    def recheck(self, snap: Snapshot, case: Validated, job: Job) -> tuple[Fields, Permission]:
        state = active(snap, case.frozen.plan.digest)
        require(
            state["attempts"]
            and state["attempts"][-1]["attempt"] == job.attempt.raw.decode()
            and state["attempts"][-1]["outcome"] is None,
            "STALE_LEASE",
        )
        h = self.history
        permission, item = self.check(snap, case, state, job.invocation.payload["workflow_step_id"])
        require(
            item == job.invocation
            and h.store.epoch() == job.attempt.payload["coordinator_epoch"]
            and permission.cut == h.store.prefix(),
            "STALE_LEASE",
        )
        return state, permission

    def _open(self, snap: Snapshot, case: Validated, job: Job, vault: Vault) -> str:
        state, permission = self.recheck(snap, case, job)
        h = self.history
        consumption = checked(self.codec, "Consumption", state["consumption"].encode())
        require(consumption.payload["invocation"] == job.invocation.digest, "INPUT_MISMATCH")
        with h.store.observation_boundary():
            require(permission.cut == h.store.prefix(), "STALE_REVISION")
            self.guard(job, permission)
            require(permission.cut == h.store.prefix(), "STALE_REVISION")
            observation = vault.open_fixture(consumption)
        require(
            observation.spend == consumption.payload["intent"]
            and observation.plan == case.frozen.plan.raw
            and observation.family == case.frozen.family.raw
            and observation.admission.cohort == h.program.cohorts[len(snap.state["closed"]) + 1],
            "INPUT_MISMATCH",
        )
        candidate = realize_fixture(
            self.codec, Opened(case, observation), case.trial.request, case.pre.digest
        )
        require(
            candidate.inputs.template == case.pre.template.design
            and candidate.inputs.family == case.pre.family.key,
            "DESIGN_MISMATCH",
        )
        h.allow("reconstruction", candidate.digest)
        return candidate.inputs.realization

    def _dispatch(self, trial: Trial, key: str, step: str, vault: Vault) -> tuple[Job, str | None]:
        h = self.history
        with h.command("dispatch", key) as snap:
            case = self.approval.current(snap, trial, key)
            state = active(snap, key)
            job = self.begin(snap, case, state, step)
            # Never remount following a crash. An ambiguous first attempt is terminal.
            realization = self._open(snap, case, job, vault) if not state["winners"] else None
            _, permission = self.recheck(snap, case, job)
            state["attempts"][-1]["realization"] = realization
            h.save(
                snap, "DISPATCHED", cut=permission.cut, guard=lambda: self.guard(job, permission)
            )
            h.online(snap)
            require(snap.floor.prefix == h.store.prefix(), "STALE_REVISION")
            self.guard(job, permission)
            return job, realization

    def _failed(self, trial: Trial, key: str, job: Job) -> None:
        h = self.history
        with h.command("terminated_transient", job.attempt.digest) as snap:
            case = self.approval.current(snap, trial, key)
            state, permission = self.recheck(snap, case, job)
            last = state["attempts"][-1]
            restart = bool(state["winners"]) and job.attempt.payload["attempt_number"] == 1
            last.update(
                outcome="transient" if restart else "failed",
                retry_at=plus(h.port.clock(), 1) if restart else None,
            )
            if not restart:
                state["fence"] = "failed"
                snap.state["stopped"] = True
            h.save(snap, "INTERRUPTED", cut=permission.cut, guard=permission.guard)

    def run(
        self, trial: Trial, key: str, step: str, vault: Vault, worker: Callable[[Job], Result]
    ) -> None:
        job, realization = self._dispatch(trial, key, step, vault)
        try:
            result = worker(job)
        except Transient:
            self._failed(trial, key, job)
            raise
        self._commit(trial, key, job, result, realization)

    def _commit(
        self, trial: Trial, key: str, job: Job, result: Result, realization: str | None
    ) -> None:
        h = self.history
        with h.command("commit", key) as snap:
            case = self.approval.current(snap, trial, key)
            state, permission = self.recheck(snap, case, job)
            require(
                "realization" in state["attempts"][-1]
                and state["attempts"][-1]["realization"] == realization
                and job == result.job
                and job.image == case.trial.image
                and job.inputs
                == resolve(self.codec, case, state, job.invocation.payload["workflow_step_id"]),
                "INPUT_MISMATCH",
            )
            entry = winner(
                self.codec,
                case,
                job,
                result.content,
                len(state["winners"]),
                realization,
                h.port.clock(),
                permission.proof,
            )
            state["winners"].append(entry)
            state["attempts"][-1]["outcome"] = "succeeded"
            h.save(
                snap,
                "FIXTURE_COMMIT",
                cut=permission.cut,
                guard=lambda: self.guard(job, permission),
            )
        self.index(trial, key)

    def index(self, trial: Trial, key: str) -> None:
        """Attach a committed projection to T02. Safe to repeat after interruption."""
        h = self.history
        with h.command("index", key) as snap:
            case = self.approval.current(snap, trial, key)
            state = active(snap, key)
            h.online(snap)
            require(state["winners"], "PUBLICATION_REQUIRED")
            entry = state["winners"][-1]
            output = checked(self.codec, "Artifact", entry["artifact"].encode())
            inv = checked(self.codec, "Invocation", entry["invocation"].encode())
            inputs = inv.payload["resolved_input_artifacts"]
            self.approval.live(
                snap, case, tuple(inputs) if len(state["winners"]) > 1 else ()
            ).guard()
            c = h.coordinator
            operation = Extend(
                branch=case.frozen.branch.digest,
                asset=Asset(
                    key=output.digest,
                    versions=trial.scope.versions,
                    parents=tuple(Edge(parent=k, role="COMPUTE") for k in inputs),
                ),
            )
            if "cursor" not in entry:
                entry["cursor"] = c.revision
                h.save(snap, "INDEX_PENDING")
            c.execute(h.actor, output.payload["id"], entry["cursor"], operation)

    def close(self, trial: Trial, key: str) -> None:
        """Close this software exercise permanently with no result release or scientific pass."""
        h = self.history
        with h.command("close", key) as snap:
            case = self.approval.current(snap, trial, key)
            state = active(snap, key)
            h.online(snap)
            require(
                len(state["winners"]) == len(case.frozen.steps)
                and state["phase"] == "ACCESS_CONSUMED",
                "PUBLICATION_REQUIRED",
            )
            keys = tuple(
                checked(self.codec, "Artifact", row["artifact"].encode()).digest
                for row in state["winners"]
            )
            permission = self.approval.live(snap, case, keys)
            snap.state.setdefault("publications", []).extend(
                self.codec.decode(w["publication"].encode()).digest for w in state["winners"]
            )
            snap.state["closed"].append(state["slot"])
            snap.state["active"] = None
            snap.state["charges"][-1].update(
                slot_state="closed",
                outcome="fixture_only",
                observations=len(snap.state["observations"]),
                scientific_verdict="NOT_EVALUATED",
            )
            h.save(snap, "CLOSED", cut=permission.cut, guard=permission.guard)
