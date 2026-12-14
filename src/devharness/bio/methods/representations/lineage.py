"""Close all external edges and retain the ordered fit and application evidence."""

from __future__ import annotations

from dataclasses import dataclass, field

from devharness.bio.estimands.evidence import Builder, distinct
from devharness.bio.measurement_v3.model import Keys
from devharness.custody.v3.codec import canonical, digest_key, require

from .inputs import Cell, Data, Study
from .protocol import Strategy


@dataclass(frozen=True, slots=True)
class Closure:
    sources: frozenset[str] = frozenset()
    partitions: frozenset[str] = frozenset()
    derivatives: frozenset[str] = frozenset()
    prior: frozenset[str] = frozenset()

    def extend(self, other: Closure) -> Closure:
        return Closure(
            self.sources | other.sources,
            self.partitions | other.partitions,
            self.derivatives | other.derivatives,
            self.prior | other.prior,
        )

    def record(self, wire: Builder) -> str:
        return wire.add(
            "InformationClosure",
            sources=sorted(self.sources),
            partitions=sorted(self.partitions),
            derivatives=sorted(self.derivatives),
            prior=sorted(self.prior),
        )


def union(graph: dict[str, Closure], keys: Keys) -> Closure:
    value = Closure()
    for key in keys:
        require(key in graph, "REFERENCE_MISSING")
        value = value.extend(graph[key])
    return value


def _graph(study: Study, partitions: set[str]) -> dict[str, Closure]:
    require(0 < len(study.origins) <= 64, "RESOURCE_LIMIT")
    distinct([n.artifact for n in study.origins], "DUPLICATE_ID")
    graph: dict[str, Closure] = {}
    for node in study.origins:
        for keys in (node.parents, node.partitions, node.derivatives, node.prior):
            if keys:
                distinct(keys)
        for key in (node.artifact, *node.derivatives, *node.prior):
            digest_key(key)
        require(set(node.partitions) <= partitions, "UNKNOWN_HISTORY")
        match node.kind:
            case "observation":
                require(len(node.partitions) == 1 and not node.parents and not node.derivatives)
            case "reference":
                require(not node.partitions and not node.parents and not node.derivatives)
            case "copy":
                require(len(node.parents) == 1 and not node.partitions and not node.derivatives)
            case "learned":
                require(node.parents and node.derivatives, "UNKNOWN_HISTORY")
            case "unknown":
                require(False, "UNKNOWN_HISTORY")
        graph[node.artifact] = union(graph, node.parents).extend(
            Closure(
                frozenset((node.artifact,)),
                frozenset(node.partitions),
                frozenset(node.derivatives),
                frozenset(node.prior),
            )
        )
    return graph


@dataclass(frozen=True, slots=True)
class Ancestry:
    graph: dict[str, Closure]
    leaks: Keys
    selection: Closure


def ancestry(study: Study, panels: tuple[Data, Data]) -> Ancestry:
    partitions = {p.partition for p in panels}
    graph = _graph(study, partitions)
    selection = union(graph, (study.program.reference,))
    leaks = set()
    for data in panels:
        panel = data.panel
        keys = (panel.counts, panel.metadata, panel.features, panel.annotation, panel.test_truth)
        distinct(keys)
        closure = union(graph, keys)
        for key in (panel.counts, panel.metadata, panel.annotation, panel.test_truth):
            require(data.partition in graph[key].partitions, "UNKNOWN_HISTORY")
        require(graph[panel.counts].partitions == {data.partition}, "INPUT_MISMATCH")
        require(graph[panel.test_truth].partitions == {data.partition}, "EXPOSURE_UNSAFE")
        annotation = data.snapshot.controls.annotation
        if annotation is not None:
            require(annotation.lineage in graph[panel.metadata].derivatives, "INPUT_MISMATCH")
        for key in (*keys, study.program.reference):
            influence = graph[key]
            if (
                influence.partitions - {data.partition}
                or influence.prior
                or influence.derivatives
                or (key == study.program.reference and influence.partitions)
            ):
                leaks.add(key)
            if graph[panel.test_truth].sources & influence.sources and key != panel.test_truth:
                leaks.add(key)
        selection = selection.extend(closure)
    require(set(graph) == selection.sources, "KEY_MISMATCH")
    if study.fit == "joint":
        leaks.add("joint_fit")
    return Ancestry(graph, tuple(sorted(leaks)), selection)


@dataclass
class Trace:
    """One ordered full fit or donor refit. A stage inherits all upstream influences."""

    wire: Builder
    study: Study
    ancestry: Ancestry
    strategy: Strategy
    training: tuple[Data, ...]
    application: Data
    train: tuple[Cell, ...]
    apply: tuple[Cell, ...]
    chain: list[str] = field(default_factory=list)
    closure: Closure = Closure()

    def stage(self, name: str, algorithm: str, learned: object) -> str:
        wire = self.wire
        app = self.application
        panels = tuple(d.panel for d in self.training)
        sources = tuple(key for p in panels for key in (p.counts, p.metadata, p.features))
        features = tuple(p.features for p in panels)
        labels = (
            tuple(p.annotation for p in panels)
            if name in ("annotation", "order", "program")
            else ()
        )
        if name == "program":
            labels = (*labels, self.study.program.reference)
        self.closure = self.closure.extend(union(self.ancestry.graph, sources + labels))
        parameters = wire.artifact(
            "representations.learned/1",
            canonical(
                {
                    "stage": name,
                    "training": [r.key for r in self.train],
                    "application": [r.key for r in self.apply],
                    "application_design": app.panel.retained,
                    "training_designs": [p.retained for p in panels],
                    "previous": self.chain[-1] if self.chain else None,
                    "values": learned,
                }
            ),
        )
        transform = wire.add(
            "Transformation",
            algorithm=algorithm,
            implementation=self.strategy.implementation,
            parameters=wire.parameters({"stage": name, "settings": self.strategy.settings}),
        )
        key = wire.add(
            "TrainingLineage",
            transform_id=transform,
            training_partitions=sorted(self.closure.partitions),
            application_partitions=[app.partition],
            learned_parameters=parameters,
            training_inputs=sorted(self.closure.sources),
            feature_selection_inputs=sorted(set(features)),
            annotation_sources=sorted(set(labels)),
            permitted_outcome_access=wire.add(
                "AccessPolicy", audience=[], outcome_access="discovery"
            ),
            training_closure=self.closure.record(wire),
            estimand_compatibility=self.study.compatibility,
        )
        self.chain.append(key)
        self.closure = self.closure.extend(Closure(derivatives=frozenset((key,))))
        return key
