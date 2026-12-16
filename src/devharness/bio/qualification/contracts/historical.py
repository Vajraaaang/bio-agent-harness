"""Forensic identification of revision-one evidence, with no current validation API."""

from dataclasses import dataclass, field
from typing import Literal

from devharness.custody.v3.codec import Context, canonical, require

from .wire import original, sha, shape

WITHDRAWN = "f1a59fb29ceb8ed5f1f751e803631c0baaeca179"
TABLE = "36719c42c2f0f47f173864b87070c5541dde1d885f3d740a5ea1a41e54dc238b"


@dataclass(frozen=True, slots=True)
class Historical:
    raw: bytes
    digest: str
    disposition: Literal["WITHDRAWN"] = field(init=False, default="WITHDRAWN")
    enabled: Literal[False] = field(init=False, default=False)
    authority: Literal["NONE"] = field(init=False, default="NONE")
    clinical_release_allowed: Literal[False] = field(init=False, default=False)


def inspect_original(raw: bytes, context: Context, kind: str, table: bytes) -> Historical:
    """Reproduce envelope bytes and identity only. Never return a live graph or verdict."""
    require(sha(table) == TABLE, "UNKNOWN_VERSION")
    fields = original(table)["layouts"]["E"]
    require(kind in fields and context.workspace_mode == "public_only", "WRONG_DOMAIN")
    obj = original(raw)
    require(
        type(obj) is dict and obj.get("format") == "qualification.development/1", "UNKNOWN_VERSION"
    )
    shape("I", context.workspace_id)
    shape("I", context.privacy_domain_id)
    body = obj.get("payload")
    require(type(body) is dict and set(body) == {s.split(":")[0] for s in fields[kind].split()})
    require(
        raw
        == canonical(
            dict(
                format="qualification.development/1",
                kind=kind,
                domain=context.privacy_domain_id,
                workspace=context.workspace_id,
                clinical_release_allowed=False,
                payload=body,
            )
        ),
        "WRONG_DOMAIN",
    )
    return Historical(
        raw, sha(b"devharness.qualification.development/1/" + kind.encode() + b"\0" + raw)
    )
