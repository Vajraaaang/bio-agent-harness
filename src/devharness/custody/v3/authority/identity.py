"""Curator-supplied complete closures, never inferred from workspace labels."""

from dataclasses import dataclass

from ..codec import Codec, Refusal, digest_key, require


@dataclass(frozen=True, slots=True)
class Cohort:
    partition_id: str
    units: tuple[str, ...]
    relationships: tuple[str, ...]
    provenance: tuple[str, ...]
    prior: str

    def wire(self) -> dict[str, object]:
        return dict(
            partition=self.partition_id,
            units=list(self.units),
            related=list(self.relationships),
            sources=list(self.provenance),
            prior=self.prior,
        )


class Registry:
    def __init__(self, codec: Codec, cohorts: tuple[Cohort, ...]):
        seen: set[str] = set()
        require(type(cohorts) is tuple and cohorts, "UNKNOWN_HISTORY")
        for item in cohorts:
            require(item.prior == "known", "UNKNOWN_HISTORY")
            for group in (item.units, item.relationships, item.provenance):
                require(type(group) is tuple and group, "UNKNOWN_HISTORY")
            for identity in (item.partition_id, *item.units, *item.relationships):
                codec.validate("I", identity)
            for source in item.provenance:
                digest_key(source)
            for key in (item.partition_id, *item.units, *item.relationships, *item.provenance):
                require(key not in seen, "SCOPE_FENCED")
                seen.add(key)
        self.cohorts = cohorts

    def partition(self, key: str) -> Cohort:
        for item in self.cohorts:
            if item.partition_id == key:
                return item
        raise Refusal("UNKNOWN_HISTORY")
