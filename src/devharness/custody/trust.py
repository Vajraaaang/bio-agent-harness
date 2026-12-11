"""Ed25519 key validation, dual-role approval verification, and detached signing."""

from __future__ import annotations

import base64
import binascii
import errno
import hashlib
import os
import secrets
import stat
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from nacl.bindings import (
    crypto_core_ed25519_add,
    crypto_core_ed25519_is_valid_point,
    crypto_scalarmult_ed25519_noclamp,
)
from nacl.exceptions import CryptoError
from pydantic import field_validator, model_validator

from devharness.custody.canonical import (
    Digest,
    FrozenContract,
    NonemptyText,
    canonical_json_bytes,
    parse_strict_json,
    sha256_bytes,
    sha256_json,
    utc_now,
)
from devharness.custody.fs import (
    DIR_FLAGS,
    FILE_FLAGS,
    canonical_workspace_path,
    write_file_atomic,
)

_IDENTITY = b"\x01" + bytes(31)
_ORDER_MINUS_ONE = (2**252 + 27742317777372353535851937790883648493 - 1).to_bytes(32, "little")
MAX_APPROVAL_TTL_SECONDS = 86_400
TRUST_DIRNAME = ".devharness-trust"
TRUST_FILENAME = "signers.json"

SignerRole = Literal["author", "reviewer", "operator", "calibrator"]
ACCEPTABLE_ROLE_PAIRS: tuple[frozenset[SignerRole], ...] = (
    frozenset({"author", "reviewer"}),
    frozenset({"author", "operator"}),
    frozenset({"operator", "reviewer"}),
)


def has_valid_dual_approval_pair(rows: Sequence[Mapping[str, Any]]) -> bool:
    """Return True iff an existential pair has distinct subjects, distinct keys, and valid roles."""
    for i, r1 in enumerate(rows):
        s1 = str(r1["signer_id"])
        k1 = str(r1["public_key_sha256"])
        role1 = str(r1["role"])
        for r2 in rows[i + 1 :]:
            if (
                s1 != str(r2["signer_id"])
                and k1 != str(r2["public_key_sha256"])
                and frozenset({role1, str(r2["role"])}) in ACCEPTABLE_ROLE_PAIRS
            ):
                return True
    return False


def validate_public_point(raw: bytes) -> None:
    """Admit only canonical nonzero prime-order Ed25519 public points via libsodium."""
    if type(raw) is not bytes or len(raw) != 32:
        raise ValueError("Ed25519 public point must contain exactly 32 bytes")
    try:
        valid = bool(crypto_core_ed25519_is_valid_point(raw))
        if valid:
            inverse = crypto_scalarmult_ed25519_noclamp(_ORDER_MINUS_ONE, raw)
            valid = crypto_core_ed25519_add(inverse, raw) == _IDENTITY
    except CryptoError as error:
        raise ValueError("Ed25519 public point validation failed") from error
    if not valid:
        raise ValueError("Ed25519 public key must be a canonical nonzero prime-order point")


def load_public_key_pem(pem: str) -> Ed25519PublicKey:
    """Load an ASCII PEM Ed25519 public key and validate its prime-order point."""
    try:
        key = serialization.load_pem_public_key(pem.encode("ascii"))
    except (ValueError, TypeError, UnicodeError) as error:
        raise ValueError("Invalid Ed25519 PEM public key") from error
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("Trusted key must be Ed25519")
    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    validate_public_point(raw)
    return key


def load_private_key_pem(pem: str) -> Ed25519PrivateKey:
    """Load an unencrypted ASCII PEM Ed25519 private key."""
    try:
        key = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
    except (ValueError, TypeError, UnicodeError) as error:
        raise ValueError("Invalid Ed25519 PEM private key") from error
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("Signing key must be Ed25519")
    return key


def public_key_fingerprint(pem: str) -> str:
    """Return SHA-256 hex digest of raw 32-byte Ed25519 public key."""
    key = load_public_key_pem(pem)
    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()


def generate_ed25519_keypair() -> tuple[str, str]:
    """Generate a fresh (private_pem, public_pem) Ed25519 keypair."""
    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    pub_pem = (
        priv.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode("ascii")
    )
    return priv_pem, pub_pem


def ensure_aware_utc(value: datetime) -> datetime:
    """Normalize a timezone-aware datetime to UTC."""
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must have an explicit timezone")
    return value.astimezone(UTC)


def validate_canonical_ed25519_b64(value: str) -> str:
    """Ensure signature is canonical base64 encoding of exactly 64 bytes."""
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("Signature must be canonical base64") from error
    if len(decoded) != 64 or base64.b64encode(decoded).decode("ascii") != value:
        raise ValueError("Signature must encode exactly 64 Ed25519 bytes as canonical base64")
    return value


class TrustedSigner(FrozenContract):
    """Registered Ed25519 public key bound to an explicit subject and role."""

    key_id: NonemptyText
    subject_id: NonemptyText
    role: SignerRole
    public_key_pem: NonemptyText

    @field_validator("public_key_pem")
    @classmethod
    def valid_public_key(cls, value: str) -> str:
        load_public_key_pem(value)
        return value


class ApprovalPayload(FrozenContract):
    """Cryptographically signed approval payload bound to an immutable plan."""

    schema_version: Literal["devharness.approval/2"] = "devharness.approval/2"
    algorithm: Literal["Ed25519"] = "Ed25519"
    plan_sha256: Digest
    plan_id: NonemptyText
    session_id: NonemptyText
    revision: int
    key_id: NonemptyText
    signer_id: NonemptyText
    role: SignerRole
    nonce: NonemptyText
    issued_at: datetime
    expires_at: datetime

    @field_validator("issued_at", "expires_at")
    @classmethod
    def timezone_required(cls, value: datetime) -> datetime:
        return ensure_aware_utc(value)

    @model_validator(mode="after")
    def chronological_validity(self) -> ApprovalPayload:
        if self.expires_at <= self.issued_at:
            raise ValueError("Approval expiry must be after issue time")
        if (self.expires_at - self.issued_at).total_seconds() > MAX_APPROVAL_TTL_SECONDS:
            raise ValueError(f"Approval TTL cannot exceed {MAX_APPROVAL_TTL_SECONDS} seconds")
        return self

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(self.model_dump(mode="json"))


class SignedApproval(FrozenContract):
    """ApprovalPayload + canonical base64 Ed25519 signature."""

    payload: ApprovalPayload
    signature: NonemptyText

    @field_validator("signature")
    @classmethod
    def canonical_signature(cls, value: str) -> str:
        return validate_canonical_ed25519_b64(value)

    def approval_sha256(self) -> str:
        return sha256_bytes(canonical_json_bytes(self.model_dump(mode="json")))


def build_approval_payload(
    *,
    plan_sha256: str,
    plan_id: str,
    session_id: str,
    revision: int,
    signer: TrustedSigner,
    ttl_seconds: int = 3600,
    now: datetime | None = None,
) -> ApprovalPayload:
    """Construct a fresh ApprovalPayload for signing."""
    if ttl_seconds <= 0 or ttl_seconds > MAX_APPROVAL_TTL_SECONDS:
        raise ValueError(f"Approval TTL must be in (0, {MAX_APPROVAL_TTL_SECONDS}]")
    issued = ensure_aware_utc(now or utc_now())
    return ApprovalPayload(
        plan_sha256=plan_sha256,
        plan_id=plan_id,
        session_id=session_id,
        revision=revision,
        key_id=signer.key_id,
        signer_id=signer.subject_id,
        role=signer.role,
        nonce=secrets.token_hex(16),
        issued_at=issued,
        expires_at=issued + timedelta(seconds=ttl_seconds),
    )


def sign_approval(payload: ApprovalPayload, private_key_pem: str) -> SignedApproval:
    """Sign an ApprovalPayload using an Ed25519 private key."""
    key = load_private_key_pem(private_key_pem)
    sig = base64.b64encode(key.sign(payload.canonical_bytes())).decode("ascii")
    return SignedApproval(payload=payload, signature=sig)


def _index_registry(
    signers: Sequence[TrustedSigner | Mapping[str, Any]] | Mapping[str, Any],
) -> dict[str, tuple[TrustedSigner, Ed25519PublicKey, str]]:
    if not signers:
        raise ValueError("A nonempty configured signer registry is required")
    entries = list(signers.values()) if isinstance(signers, Mapping) else list(signers)
    registry: dict[str, tuple[TrustedSigner, Ed25519PublicKey, str]] = {}
    fingerprints: set[str] = set()
    for entry in entries:
        signer = (
            entry if isinstance(entry, TrustedSigner) else TrustedSigner.model_validate(dict(entry))
        )
        pub = load_public_key_pem(signer.public_key_pem)
        fp = public_key_fingerprint(signer.public_key_pem)
        if signer.key_id in registry or fp in fingerprints:
            raise ValueError("Signer registry keys and public-key fingerprints must be distinct")
        registry[signer.key_id] = (signer, pub, fp)
        fingerprints.add(fp)
    return registry


def verify_approval(
    *,
    plan_sha256: str,
    plan_id: str,
    session_id: str,
    approval: SignedApproval | Mapping[str, Any],
    signers: Sequence[TrustedSigner | Mapping[str, Any]] | Mapping[str, Any],
    allowed_roles: set[SignerRole] | None = None,
    expected_revision: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify a single Ed25519 approval against a trusted signer registry."""
    verified_at = ensure_aware_utc(now or utc_now())
    registry = _index_registry(signers)
    parsed = (
        approval
        if isinstance(approval, SignedApproval)
        else SignedApproval.model_validate(approval)
    )
    payload = parsed.payload
    if (payload.plan_sha256, payload.plan_id, payload.session_id) != (
        plan_sha256,
        plan_id,
        session_id,
    ):
        raise ValueError("Approval does not bind the target plan")
    if expected_revision is not None and payload.revision != expected_revision:
        raise ValueError(
            f"Approval revision {payload.revision} != expected session revision {expected_revision}"
        )
    if payload.issued_at > verified_at or payload.expires_at <= verified_at:
        raise ValueError("Approval is expired or issued in the future")
    if payload.key_id not in registry:
        raise ValueError("Approval key is absent from the configured signer registry")
    signer, pub, fp = registry[payload.key_id]
    if payload.signer_id != signer.subject_id or payload.role != signer.role:
        raise ValueError("Approval signer or role does not match registered key")
    if allowed_roles is not None and signer.role not in allowed_roles:
        raise ValueError(f"Signer role '{signer.role}' not permitted for this gate")
    try:
        pub.verify(base64.b64decode(parsed.signature, validate=True), payload.canonical_bytes())
    except InvalidSignature as error:
        raise ValueError("Invalid Ed25519 approval signature") from error
    return {
        "approval_sha256": parsed.approval_sha256(),
        "plan_sha256": payload.plan_sha256,
        "plan_id": payload.plan_id,
        "session_id": payload.session_id,
        "revision": payload.revision,
        "nonce": payload.nonce,
        "key_id": payload.key_id,
        "signer_id": payload.signer_id,
        "role": payload.role,
        "public_key_sha256": fp,
        "signature": parsed.signature,
        "payload_json": payload.canonical_bytes().decode("utf-8"),
        "verified_at": verified_at.isoformat(),
    }


def verify_dual_approvals(
    *,
    plan_sha256: str,
    plan_id: str,
    session_id: str,
    approvals: Sequence[SignedApproval | Mapping[str, Any]],
    signers: Sequence[TrustedSigner | Mapping[str, Any]] | Mapping[str, Any],
    required_roles: tuple[SignerRole, SignerRole] = ("author", "reviewer"),
    acceptable_role_pairs: Sequence[Collection[SignerRole]] | None = None,
    expected_revision: int | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Verify two distinct-subject, distinct-key Ed25519 approvals covering required_roles."""
    if len(approvals) != 2:
        raise ValueError("Exactly two signed approvals are required")
    pairs = acceptable_role_pairs or (required_roles,)
    all_roles: set[SignerRole] = {r for pair in pairs for r in pair}
    receipts = [
        verify_approval(
            plan_sha256=plan_sha256,
            plan_id=plan_id,
            session_id=session_id,
            approval=item,
            signers=signers,
            allowed_roles=all_roles,
            expected_revision=expected_revision,
            now=now,
        )
        for item in approvals
    ]
    if receipts[0]["signer_id"] == receipts[1]["signer_id"]:
        raise ValueError("Dual approval requires distinct signer subjects")
    if receipts[0]["public_key_sha256"] == receipts[1]["public_key_sha256"]:
        raise ValueError("Dual approval requires distinct Ed25519 public keys")
    if receipts[0]["nonce"] == receipts[1]["nonce"]:
        raise ValueError("Dual approval nonces must be distinct")
    seen_roles = {receipts[0]["role"], receipts[1]["role"]}
    if not any(seen_roles == set(pair) for pair in pairs):
        raise ValueError(f"Dual approval requires one of role pairs {pairs}")
    return receipts


class TrustStore(FrozenContract):
    """Operator-managed persistent Ed25519 trusted signer registry."""

    schema_version: Literal["devharness.trust-store/2"] = "devharness.trust-store/2"
    signers: tuple[TrustedSigner, ...]
    store_sha256: Digest


def _trust_store_digest(signers: Sequence[TrustedSigner]) -> str:
    return sha256_json(
        {
            "schema_version": "devharness.trust-store/2",
            "signers": [s.model_dump(mode="json") for s in signers],
        }
    )


def _prepare_existing_trust_file(dir_fd: int, *, overwrite: bool) -> int | None:
    try:
        existing_fd = os.open(TRUST_FILENAME, FILE_FLAGS | os.O_RDONLY, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PermissionError("Trust store file cannot be a symlink") from exc
        raise PermissionError(f"Trust store file cannot be opened safely: {exc}") from exc
    try:
        if not overwrite:
            raise PermissionError("Trust store already exists; use add_trusted_signer")
        finfo = os.fstat(existing_fd)
        if (
            finfo.st_uid != os.getuid()
            or not stat.S_ISREG(finfo.st_mode)
            or finfo.st_nlink != 1
            or (stat.S_IMODE(finfo.st_mode) & 0o077) != 0
        ):
            raise PermissionError(
                "Trust store file must be owner-only regular non-symlink with nlink=1"
            )
        orig_mode = stat.S_IMODE(finfo.st_mode)
        if orig_mode != 0o600:
            os.fchmod(existing_fd, 0o600)
        return orig_mode
    finally:
        os.close(existing_fd)


def _set_trust_file_mode_checked(dir_fd: int, mode: int) -> None:
    fd = os.open(TRUST_FILENAME, FILE_FLAGS | os.O_RDONLY, dir_fd=dir_fd)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError(
                "Trust store file must be owner-only regular non-symlink with nlink=1"
            )
        os.fchmod(fd, mode)
    finally:
        os.close(fd)


def init_trust_store(
    workspace: Path,
    signers: Sequence[TrustedSigner],
    *,
    overwrite: bool = False,
) -> TrustStore:
    """Persist an operator-managed owner-only Ed25519 trust store outside MCP write paths."""
    root = canonical_workspace_path(workspace)
    _ = _index_registry(signers)
    ordered = tuple(sorted(signers, key=lambda s: s.key_id))
    store = TrustStore(signers=ordered, store_sha256=_trust_store_digest(ordered))
    trust_dir = root / TRUST_DIRNAME
    if trust_dir.is_symlink():
        raise PermissionError("Trust store directory cannot be a symlink")
    trust_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent_fd = os.open(root, DIR_FLAGS)
    try:
        try:
            dir_fd = os.open(TRUST_DIRNAME, DIR_FLAGS, dir_fd=parent_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise PermissionError(
                    "Trust store directory cannot be a symlink or non-directory"
                ) from exc
            raise PermissionError(f"Trust store directory cannot be opened safely: {exc}") from exc
        try:
            dir_info = os.fstat(dir_fd)
            if dir_info.st_uid != os.getuid() or (stat.S_IMODE(dir_info.st_mode) & 0o077) != 0:
                raise PermissionError("Trust store directory must be owner-only")
            orig_mode = _prepare_existing_trust_file(dir_fd, overwrite=overwrite)
            try:
                write_file_atomic(
                    dir_fd,
                    TRUST_FILENAME,
                    canonical_json_bytes(store.model_dump(mode="json")),
                    mode=0o600,
                )
            except Exception:
                if orig_mode is not None and orig_mode != 0o600:
                    try:
                        _set_trust_file_mode_checked(dir_fd, orig_mode)
                    except (OSError, PermissionError):
                        pass
                raise
            _set_trust_file_mode_checked(dir_fd, 0o400)
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        os.close(parent_fd)
    return store


def add_trusted_signer(workspace: Path, signer: TrustedSigner) -> TrustStore:
    """Register an additional trusted operator/author/reviewer signer via operator CLI."""
    existing = load_trust_store(workspace, required=False)
    merged = list(existing.values()) + [signer]
    return init_trust_store(workspace, merged, overwrite=True)


def load_trust_store(workspace: Path, *, required: bool = True) -> dict[str, TrustedSigner]:
    """Load and cryptographically validate the persistent workspace Ed25519 trust store."""
    root = canonical_workspace_path(workspace)
    trust_dir = root / TRUST_DIRNAME
    trust_path = trust_dir / TRUST_FILENAME
    if trust_dir.is_symlink() or trust_path.is_symlink():
        raise PermissionError("Trust store path cannot be a symlink")
    if trust_dir.exists() and not trust_dir.is_dir():
        raise PermissionError("Trust store directory must be a directory")
    if not trust_path.exists():
        if required:
            raise PermissionError(
                "Workspace Ed25519 trust store missing; run 'devharness approve trust-add'"
            )
        return {}
    parent_fd = os.open(root, DIR_FLAGS)
    try:
        try:
            tdir_fd = os.open(TRUST_DIRNAME, DIR_FLAGS, dir_fd=parent_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise PermissionError(
                    "Trust store directory cannot be a symlink or non-directory"
                ) from exc
            raise PermissionError(f"Trust store directory cannot be opened safely: {exc}") from exc
        try:
            dir_info = os.fstat(tdir_fd)
            if dir_info.st_uid != os.getuid() or (stat.S_IMODE(dir_info.st_mode) & 0o077) != 0:
                raise PermissionError("Trust store directory must be owner-only")
            try:
                fd = os.open(TRUST_FILENAME, FILE_FLAGS | os.O_RDONLY, dir_fd=tdir_fd)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise PermissionError("Trust store file cannot be a symlink") from exc
                raise PermissionError(f"Trust store file cannot be opened safely: {exc}") from exc
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if (
                    info.st_uid != os.getuid()
                    or not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or (stat.S_IMODE(info.st_mode) & 0o077) != 0
                ):
                    raise PermissionError("Trust store file must be owner-only regular non-symlink")
                raw = stream.read(131_073)
        finally:
            os.close(tdir_fd)
    finally:
        os.close(parent_fd)
    if len(raw) > 131_072:
        raise ValueError("Trust store exceeds maximum size")
    store = TrustStore.model_validate(parse_strict_json(raw))
    if store.store_sha256 != _trust_store_digest(store.signers):
        raise PermissionError("Trust store digest mismatch")
    indexed = _index_registry(store.signers)
    return {kid: entry[0] for kid, entry in indexed.items()}


def sign_detached(payload: Mapping[str, Any], private_key_pem: str) -> str:
    """Sign an arbitrary JSON-canonicalizable mapping and return canonical base64."""
    key = load_private_key_pem(private_key_pem)
    raw = canonical_json_bytes(dict(payload))
    return base64.b64encode(key.sign(raw)).decode("ascii")


def verify_detached(payload: Mapping[str, Any], signature_b64: str, public_key_pem: str) -> str:
    """Verify a detached Ed25519 signature and return the public-key SHA-256 fingerprint."""
    validate_canonical_ed25519_b64(signature_b64)
    pub = load_public_key_pem(public_key_pem)
    raw = canonical_json_bytes(dict(payload))
    try:
        pub.verify(base64.b64decode(signature_b64, validate=True), raw)
    except InvalidSignature as error:
        raise ValueError("Invalid detached Ed25519 signature") from error
    return public_key_fingerprint(public_key_pem)
