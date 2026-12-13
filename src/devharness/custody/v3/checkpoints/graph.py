"""Structural reducer. No scientific or principal verdict is inferred here."""

from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256

from pydantic import ValidationError

from ..codec import Refusal, canonical, require
from .model import (
    Admit,
    Apply,
    Asset,
    Barrier,
    Command,
    Cut,
    Entry,
    Extend,
    Fork,
    Impact,
    Operation,
    Preview,
)


def digest(raw: bytes) -> str:
    return sha256(b"devharness.checkpoints/1\0" + raw).hexdigest()


@dataclass
class State:
    head: str
    revision: int = 0
    assets: dict[str, Asset] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    branches: dict[str, set[str]] = field(default_factory=dict)
    roots: dict[str, frozenset[str]] = field(default_factory=dict)
    admissions: dict[str, str] = field(default_factory=dict)
    forks: dict[str, Fork] = field(default_factory=dict)
    cuts: dict[str, Cut] = field(default_factory=dict)
    retired: set[str] = field(default_factory=set)
    barriers: set[str] = field(default_factory=set)
    corrections: set[str] = field(default_factory=set)
    stale: set[str] = field(default_factory=set)
    previews: dict[str, tuple[int, str, Impact]] = field(default_factory=dict)
    snapshots: dict[str, str] = field(default_factory=dict)
    results: dict[tuple[str, str], tuple[Command, str, Impact]] = field(default_factory=dict)

    def resolve(self, name: str) -> str:
        require(name in self.names, "REFERENCE_MISSING")
        return self.names[name]

    def ancestors(self, items: set[str]) -> set[str]:
        seen = set[str]()
        todo = list(items)
        while todo:
            key = todo.pop()
            if key not in seen:
                require(key in self.assets, "REFERENCE_MISSING")
                seen.add(key)
                todo.extend(e.parent for e in self.assets[key].parents if e.role != "EXPOSURE")
        return seen

    def descendants(self, changed: tuple[str, ...]) -> set[str]:
        children = defaultdict[str, set[str]](set)
        for k, a in self.assets.items():
            for e in a.parents:
                if e.role != "EXPOSURE" and a.kind != "exposure":
                    children[e.parent].add(k)
        seen = set[str]()
        todo = list(changed)
        while todo:
            key = todo.pop()
            require(key in self.assets and self.assets[key].kind != "exposure", "SCOPE_UNKNOWN")
            if key not in seen:
                seen.add(key)
                todo.extend(children[key] - seen)
        return seen

    def impact(self, affected: set[str], retained: set[str], *, defect: bool = False) -> Impact:
        return Impact(
            affected=tuple(sorted(affected)),
            retained=tuple(sorted(retained)),
            aims=tuple(sorted({aim for k in affected for aim in self.assets[k].aims})),
            checkpoints=tuple(
                sorted(k for k, cut in self.cuts.items() if not affected.isdisjoint(cut.retained))
            )
            if defect
            else (),
            withdrawals=tuple(sorted(k for k in affected if self.assets[k].kind == "seal"))
            if defect
            else (),
        )

    def inputs(self, op: Extend | Cut | Fork) -> set[str]:
        require(op.branch in self.branches and op.branch not in self.retired, "SOURCE_INELIGIBLE")
        if isinstance(op, Extend):
            return {e.parent for e in op.asset.parents if e.role != "EXPOSURE"}
        if isinstance(op, Cut):
            require(len(set(op.retained)) == len(op.retained), "DUPLICATE_ID")
            return set(op.retained)
        if op.target == "INPUT_ROOT":
            return set(self.roots[op.branch])
        require(op.target is not None, "CHECKPOINT_INELIGIBLE")
        cut = self.cuts.get(op.target or "")
        require(cut and cut.branch == op.branch, "CHECKPOINT_INELIGIBLE")
        return set(self.cuts[op.target or ""].retained)

    def plan(self, op: Operation) -> Impact:
        if isinstance(op, Barrier):
            require(op.correction not in self.corrections, "DUPLICATE_ID")
            return Impact()
        if isinstance(op, Preview):
            require(op.correction in self.barriers, "INVALID_TRANSITION")
            affected = self.descendants(op.changed)
            return self.impact(affected, set(self.assets) - affected - self.stale, defect=True)
        if isinstance(op, Apply):
            require(
                op.correction in self.barriers and op.correction in self.previews,
                "IMPACT_UNREVIEWED",
            )
            revision, preview, impact = self.previews[op.correction]
            require((revision, preview) == (self.revision, op.preview), "IMPACT_UNREVIEWED")
            return impact
        require(not self.barriers, "SCOPE_FENCED")
        if isinstance(op, Admit):
            require(op.branch not in self.branches, "DUPLICATE_ID")
            names = set[str]()
            for asset in op.roots:
                require(
                    not asset.parents and asset.node is None and asset.kind == "artifact",
                    "INPUT_MISMATCH",
                )
                self.check_asset(asset, names)
            return Impact(retained=tuple(sorted(a.key for a in op.roots)))
        return self.branch_plan(op)

    def check_asset(self, asset: Asset, names: set[str]) -> None:
        ids = [v.entity_id for v in asset.versions]
        require(ids == sorted(set(ids)), "DUPLICATE_ID")
        for name in (asset.key, *asset.aliases):
            require(name not in self.names and name not in names, "DUPLICATE_ID")
            names.add(name)
        for e in asset.parents:
            require(e.parent in self.assets, "REFERENCE_MISSING")
            parent = self.assets[e.parent]
            require(e.revision == parent.revision, "STALE_REVISION")
            require((e.role == "EXPOSURE") == (parent.kind == "exposure"), "INPUT_MISMATCH")

    def branch_plan(self, op: Extend | Cut | Fork) -> Impact:
        selected = self.inputs(op)
        path = self.branches[op.branch]
        closure = self.ancestors(selected)
        require(closure <= path and not closure & self.stale, "INPUT_UNAVAILABLE")
        if isinstance(op, Extend):
            self.check_asset(op.asset, set())
            require(
                selected and set(e.parent for e in op.asset.parents) <= path, "INCOMPLETE_CLOSURE"
            )
            return Impact()
        require(closure == selected, "INCOMPLETE_CLOSURE")
        if isinstance(op, Cut):
            require(op.checkpoint not in self.cuts, "DUPLICATE_ID")
        else:
            require(op.replacement not in self.branches, "DUPLICATE_ID")
        return self.impact(path - selected, selected)

    def add(self, asset: Asset) -> None:
        self.assets[asset.key] = asset
        self.names.update(dict.fromkeys((asset.key, *asset.aliases), asset.key))

    def commit(self, cmd: Command, impact: Impact, head: str) -> None:
        op = cmd.operation
        self.revision += 1
        self.results[cmd.actor, cmd.key] = (cmd, head, impact)
        if isinstance(op, Admit):
            for asset in op.roots:
                self.add(asset)
            self.admissions[op.branch] = op.admission
            self.roots[op.branch] = frozenset(impact.retained)
            self.branches[op.branch] = set(impact.retained)
        elif isinstance(op, Extend):
            self.add(op.asset)
            self.branches[op.branch].add(op.asset.key)
        elif isinstance(op, Cut):
            self.cuts[op.checkpoint] = op
        elif isinstance(op, Fork):
            self.admissions[op.replacement] = self.admissions[op.branch]
            self.forks[op.replacement] = op
            self.branches[op.replacement] = set(impact.retained)
            self.roots[op.replacement] = self.roots[op.branch]
            if op.retire:
                self.retired.add(op.branch)
        elif isinstance(op, Barrier):
            self.corrections.add(op.correction)
            self.barriers.add(op.correction)
        elif isinstance(op, Preview):
            self.previews[op.correction] = (self.revision, head, impact)
        else:
            self.barriers.remove(op.correction)
            self.stale.update(impact.affected)

    def entities(self) -> tuple[str, ...]:
        return tuple(sorted({v.entity_id for a in self.assets.values() for v in a.versions}))

    def verify_snapshot(self, op: Operation, snapshot: str | None) -> None:
        require(isinstance(op, (Preview, Apply)) == (snapshot is not None), "UNKNOWN_HISTORY")
        if isinstance(op, Apply):
            require(self.snapshots.get(op.preview) == snapshot, "IMPACT_UNREVIEWED")

    def replay(self, seq: int, who: str, raw: bytes) -> None:
        try:
            entry = Entry.model_validate_json(raw)
        except ValidationError as exc:
            raise Refusal("UNKNOWN_HISTORY") from exc
        cmd = entry.command
        require(
            seq == self.revision + 1
            and who == cmd.actor
            and cmd.expected == self.revision
            and entry.previous == self.head
            and canonical(entry.model_dump(mode="json")) == raw
            and (who, cmd.key) not in self.results
            and self.plan(cmd.operation) == entry.impact,
            "UNKNOWN_HISTORY",
        )
        self.verify_snapshot(cmd.operation, entry.dependencies)
        self.head = digest(raw)
        if isinstance(cmd.operation, Preview) and entry.dependencies is not None:
            self.snapshots[self.head] = entry.dependencies
        self.commit(cmd, entry.impact, self.head)
