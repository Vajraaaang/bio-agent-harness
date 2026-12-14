"""Closed host-side admission manifest. Wire records retain their own T00 identities."""

from hashlib import sha256
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, ValidationError

from devharness.custody.v3.codec import Refusal, canonical, parse, require

# Only the current projection can supply a computational input. The wider type is
# solely for decoding retained receipts without changing their canonical bytes.
type CurrentProof = Literal["measurement.proof/4"]
CURRENT_PROOF: Final[CurrentProof] = "measurement.proof/4"
type ProofVersion = (
    CurrentProof | Literal["measurement.proof/1", "measurement.proof/2", "measurement.proof/3"]
)

type Keys = tuple[str, ...]
type Indices = tuple[int, ...]


class Frozen(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    def encode(self) -> bytes:
        return canonical(self.model_dump(mode="json"))

    def digest(self) -> str:
        return sha256(self.encode()).hexdigest()

    @classmethod
    def read(cls, raw: bytes) -> Self:
        require(canonical(parse(raw)) == raw)
        try:
            result = cls.model_validate_json(raw)
        except ValidationError as exc:
            raise Refusal("INVALID_SCHEMA") from exc
        require(result.encode() == raw)
        return result


class Matrix(Frozen):
    content: str
    size: int
    format: Literal["u64", "f64", "h5ad", "zarr2-zip", "parquet"]
    layer: str
    observations: Keys
    features: Keys


class Observation(Frozen):
    key: str
    sample: str
    library: str
    aliquot: str | None
    specimen: str
    unit: str | None
    block: str | None
    arm: str
    barcode: str | None = None
    batch: str | None = None
    time: str | None = None
    pool: Keys = ()


class Member(Frozen):
    parent: str
    observation: str


class Group(Frozen):
    output: str
    members: tuple[Member, ...]


class Node(Frozen):
    name: str
    matrix: Matrix
    metadata: tuple[Observation, ...]
    features: Keys
    namespace: str
    build: str
    assay: str
    unit: str
    kind: str
    scale: str | None
    lengths: Matrix | None = None
    operation: Literal["root", "copy", "subset", "merge", "sum"] = "root"
    parents: Keys = ()
    groups: tuple[Group, ...] = ()
    # Canonical T00 Attestation envelope. SourceRecord resolved by the curator port.
    attestation: str | None = None
    source: str | None = None


class Plan(Frozen):
    version: Literal["measurement.fixture/1"]
    environment: str
    partition: str
    nodes: tuple[Node, ...]


class Alignment(Frozen):
    observations: Keys
    features: Keys
    expression_rows: Indices
    expression_columns: Indices
    metadata_rows: Indices
    length_rows: Indices | None
    length_columns: Indices | None


def unique(keys: Keys) -> None:
    require(
        keys and all(k.strip() == k and k for k in keys) and len(set(keys)) == len(keys),
        "KEY_MISMATCH",
    )


def permutation(target: Keys, source: Keys) -> Indices:
    unique(target)
    unique(source)
    index = {k: i for i, k in enumerate(source)}
    require(index.keys() == set(target), "KEY_MISMATCH")
    return tuple(index[k] for k in target)


def align(node: Node) -> Alignment:
    matrix = node.matrix
    obs = tuple(sorted(matrix.observations))
    features = tuple(sorted(node.features))
    lengths = node.lengths
    return Alignment(
        observations=obs,
        features=features,
        expression_rows=permutation(obs, matrix.observations),
        expression_columns=permutation(features, matrix.features),
        metadata_rows=permutation(obs, tuple(row.key for row in node.metadata)),
        length_rows=permutation(obs, lengths.observations) if lengths else None,
        length_columns=permutation(features, lengths.features) if lengths else None,
    )
