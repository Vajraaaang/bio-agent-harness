"""Private coordinator messages v1. Asset keys identify immutable semantic revisions."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

type Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type Label = Annotated[str, Field(min_length=1, max_length=512)]
type Role = Literal[
    "MEASUREMENT",
    "MEMBERSHIP",
    "ANNOTATION",
    "FIT",
    "COMPUTE",
    "EVIDENCE",
    "CLAIM",
    "DISPLAY",
    "EXPOSURE",
]


class Message(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, revalidate_instances="always"
    )


class Version(Message):
    entity_id: Label
    revision: Annotated[int, Field(ge=0, lt=2**53)]


class Edge(Message):
    parent: Digest
    role: Role
    revision: Annotated[int, Field(ge=1, lt=2**53)] = 1


class Asset(Message):
    key: Digest
    revision: Annotated[int, Field(ge=1, lt=2**53)] = 1
    versions: Annotated[tuple[Version, ...], Field(min_length=1)]
    parents: tuple[Edge, ...] = ()
    aliases: tuple[Label, ...] = ()
    aims: tuple[Digest, ...] = ()
    kind: Literal[
        "artifact", "review", "claim", "seal", "report", "import", "cache", "exposure"
    ] = "artifact"
    node: Digest | None = None


class Admit(Message):
    op: Literal["admit"] = "admit"
    branch: Digest
    admission: Digest
    roots: Annotated[tuple[Asset, ...], Field(min_length=1)]


class Extend(Message):
    op: Literal["extend"] = "extend"
    branch: Digest
    asset: Asset


class Cut(Message):
    op: Literal["cut"] = "cut"
    branch: Digest
    checkpoint: Digest
    retained: Annotated[tuple[Digest, ...], Field(min_length=1)]


class Fork(Message):
    op: Literal["fork"] = "fork"
    branch: Digest
    target: Digest | Literal["INPUT_ROOT"] | None
    replacement: Digest
    reason: Digest
    retire: bool = True


class Barrier(Message):
    op: Literal["barrier"] = "barrier"
    correction: Digest
    reason: Digest


class Preview(Message):
    op: Literal["preview"] = "preview"
    correction: Digest
    changed: Annotated[tuple[Digest, ...], Field(min_length=1)]


class Apply(Message):
    op: Literal["apply"] = "apply"
    correction: Digest
    preview: Digest


type Operation = Annotated[
    Admit | Extend | Cut | Fork | Barrier | Preview | Apply, Field(discriminator="op")
]


class Command(Message):
    actor: Label
    key: Label
    expected: Annotated[int, Field(ge=0, lt=2**53)]
    operation: Operation


class Impact(Message):
    checkpoints: tuple[Digest, ...] = ()
    affected: tuple[Digest, ...] = ()
    retained: tuple[Digest, ...] = ()
    aims: tuple[Digest, ...] = ()
    withdrawals: tuple[Digest, ...] = ()


class Entry(Message):
    version: Literal["checkpoints/1"] = "checkpoints/1"
    previous: Digest
    custody_position: int
    custody_head: Digest
    dependencies: Digest | None
    command: Command
    impact: Impact
