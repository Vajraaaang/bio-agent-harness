"""Closed T00 migration bundle. Only raw objects are outside the domain journal."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from devharness.custody.ledger import SCHEMA_VERSION
from devharness.custody.legacy_v2.reader import Archive
from devharness.custody.v3.codec import Codec, Fields, Record, canonical, require
from devharness.custody.v3.ledger import Prefix


def manifest(a: Archive) -> bytes:
    return canonical(
        dict(
            version="legacy.snapshot/1",
            files=[[m.name, m.mode, m.length, m.digest] for m in a.members],
            outcomes=[list(r) for r in a.outcomes],
            aims=[list(r) for r in a.aims],
            stale=list(a.stale),
            signatures=[list(r) for r in a.signatures],
            public_keys=list(a.public_keys),
            exposure="unknown",
            scientific_qualification="NOT_EVALUATED",
            clinical_release_allowed=False,
        )
    )


def implementation() -> bytes:
    base = Path(__file__).resolve().parents[2]
    files = (
        "custody/legacy_v2/snapshot.py",
        "custody/legacy_v2/history.py",
        "custody/legacy_v2/emitters.py",
        "custody/legacy_v2/reader.py",
        "runtime/migration/records.py",
        "runtime/migration/service.py",
    )
    return canonical({name: (base / name).read_text(encoding="utf8") for name in files})


@dataclass(frozen=True)
class Bundle:
    receipt: Record
    records: tuple[Record, ...]
    objects: dict[str, bytes | Path]


def build(codec: Codec, archive: Archive, root: Path, cut: Prefix, plan: Fields) -> Bundle:
    records: dict[str, Record] = {}
    objects: dict[str, bytes | Path] = {}

    def add(kind_name: str, **fields: object) -> str:
        r = codec.make(kind_name, fields)
        records[r.digest] = r
        return r.digest

    definition = b"devharness.legacy-binary/1: uninterpreted sequence of octets"
    schema = sha256(definition).hexdigest()
    objects[schema] = definition
    fmt = add(
        "FormatSchema",
        name="legacy-binary",
        version="1",
        kind="binary",
        definition=schema,
        columns=[],
    )

    def reference(key: str, length: int, source: bytes | Path) -> str:
        objects[key] = source
        return add(
            "ObjectReference",
            content_sha256=key,
            byte_length=length,
            media_type="application/octet-stream",
            format_schema=fmt,
            tree_manifest=None,
        )

    def raw(data: bytes) -> str:
        return reference(sha256(data).hexdigest(), len(data), data)

    refs = {reference(m.digest, m.length, root / m.name) for m in archive.members if m.digest}
    index = raw(manifest(archive))
    inventory = add("Inventory", objects=sorted(refs | {index}), unavailable=[])
    code = raw(implementation())
    importer = add(
        "Implementation",
        code=code,
        handler=code,
        adapter=code,
        native_dependencies=[],
        reference_data=[],
    )
    origin = add(
        "LegacyOrigin",
        workspace=archive.policy.workspace_id,
        ledger=archive.ledger,
        schema=SCHEMA_VERSION,
    )
    ids = plan["allocation"]
    require(len(ids) == len(set(ids)) == len(archive.identities), "IDENTITY_CONFLICT")
    bindings = []
    entries = []
    signatures = dict(archive.signatures)
    labels = {(s, a): (state, tier) for s, a, state, tier in archive.aims}
    source = add(
        "SourceRecord",
        source="operator",
        actor_id=plan["actor"],
        original=index,
        attribution="observed",
        recorded_at=plan["time"],
    )
    evidence = add("Evidence", fact="observed", source=source, artifact=index, verified_by=None)
    for (kind, key, session), replacement in zip(archive.identities, ids, strict=True):
        require(UUID(replacement).version == 4, "IDENTITY_CONFLICT")
        binding = dict(kind=kind, original=key, session_id=session, replacement=replacement)
        bindings.append(binding)
        if kind == "aim":
            require(session is not None)
            state, tier = labels[str(session), key]
            add(
                "LegacyProjection",
                identity=add("LegacyIdentifier", **binding),
                state=state,
                tier=tier,
                status="unverified",
                bytes=index,
            )
        if kind == "approval":
            entries.append(
                dict(
                    subject=add("LegacyIdentifier", **binding),
                    status=signatures[key].split("_")[0],
                    evidence=evidence,
                )
            )
    mapping = add("IdentifierMap", source_origin=origin, bindings=bindings)
    report = add(
        "VerificationReport",
        origin=origin,
        entries=entries,
        snapshot=evidence,
        wal_included=archive.wal,
    )
    prefix = add(
        "MigrationPrefix",
        event_count=cut.sequence,
        event_head=cut.event,
        execution_root=cut.execution,
        inventory=inventory,
    )
    receipt = add(
        "MigrationReceipt",
        source_workspace_id=ids[0],
        source_ledger_id=archive.ledger,
        source_schema=SCHEMA_VERSION,
        source_policy_sha256=archive.policy.policy_sha256,
        source_event_count=archive.events,
        source_event_head=archive.head,
        source_dag_root=archive.root,
        source_dag_node_count=archive.count,
        artifact_inventory_digest=inventory,
        importer_digest=importer,
        identifier_map=mapping,
        signature_verification=report,
        external_anchor_status=plan["anchor"],
        missing_dependencies=[],
        exposure_status="unknown",
        destination_root=prefix,
    )
    return Bundle(records[receipt], tuple(records.values()), objects)
