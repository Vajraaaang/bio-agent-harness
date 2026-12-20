"""Unified `devharness` CLI entrypoint covering MCP, daemon, approval, Studio, runtime, verify."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from devharness.bio.calibration import load_calibration_manifest
from devharness.bio.kernels.registry import get_kernel, list_kernels
from devharness.custody.canonical import canonical_json_str, parse_strict_json
from devharness.custody.dag import ExecutionDAG
from devharness.custody.fs import FILE_FLAGS, canonical_workspace_path
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    add_trusted_signer,
    build_approval_payload,
    generate_ed25519_keypair,
    load_trust_store,
    public_key_fingerprint,
    sign_approval,
    verify_approval,
)
from devharness.interfaces.mcp_server import serve_stdio
from devharness.interfaces.studio_api import serve_studio
from devharness.runtime.daemon import WorkspaceDaemon, parse_stdin_startup_config
from devharness.runtime.images import (
    EngineKind,
    build_image,
    load_images_lock,
    probe_engines,
    pull_image,
    verify_image,
)

_SUPPORTED_OCI_ENGINES: frozenset[str] = frozenset({"docker", "podman"})


def _print_json(payload: Any) -> None:
    sys.stdout.write(canonical_json_str(payload) + "\n")


def _cmd_init(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    ws.mkdir(mode=0o700, parents=True, exist_ok=True)
    policy = init_workspace_policy(ws, args.mode)
    _print_json(policy.model_dump(mode="json"))
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    ws = canonical_workspace_path(Path(args.workspace).resolve())
    try:
        serve_stdio(ws)
    except PermissionError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    return 0


def _cmd_daemon(args: argparse.Namespace) -> int:
    ws = canonical_workspace_path(Path(args.workspace).resolve())
    cfg = parse_stdin_startup_config()
    daemon = WorkspaceDaemon(workspace=ws, mode=args.mode, startup_config=cfg)
    _print_json(
        {
            "status": "ready",
            "mode": daemon.mode,
            "workspace_mode": daemon.policy.workspace_mode,
            "pid": os.getpid(),
            "clinical_release_allowed": False,
        }
    )
    sys.stdout.flush()
    if getattr(args, "oneshot", False):
        daemon.close()
        return 0
    stop = False

    def _on_sig(_signum: int, _frame: Any) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)
    try:
        while not stop:
            time.sleep(0.2)
    finally:
        daemon.close()
    return 0


def _write_private_key_0600(out_path: Path, priv_pem: str) -> Path:
    target = Path(out_path).resolve()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | FILE_FLAGS, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(priv_pem)
        stream.flush()
        os.fsync(fd)
    return target


def _write_public_key_0644(out_path: Path, pub_pem: str) -> Path:
    target = Path(out_path).resolve()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | FILE_FLAGS, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(pub_pem)
        stream.flush()
        os.fsync(fd)
    return target


def _cmd_approve(args: argparse.Namespace) -> int:
    if args.approve_cmd == "keygen":
        priv, pub = generate_ed25519_keypair()
        key_path = _write_private_key_0600(Path(args.out), priv)
        pub_path = _write_public_key_0644(Path(f"{key_path}.pub"), pub)
        _print_json(
            {
                "private_key_path": str(key_path),
                "public_key_path": str(pub_path),
                "public_key_pem": pub,
                "public_key_sha256": public_key_fingerprint(pub),
                "clinical_release_allowed": False,
            }
        )
        return 0
    if args.approve_cmd == "trust-add":
        ws = canonical_workspace_path(Path(args.workspace).resolve())
        pub_pem = Path(args.public_key).read_text(encoding="utf-8")
        role: Literal["author", "reviewer", "operator", "calibrator"] = args.role
        signer = TrustedSigner(
            key_id=args.key_id,
            subject_id=args.signer_id,
            role=role,
            public_key_pem=pub_pem,
        )
        store = add_trusted_signer(ws, signer)
        _print_json(
            {
                "trusted_signers": len(store.signers),
                "store_sha256": store.store_sha256,
                "key_id": signer.key_id,
                "clinical_release_allowed": False,
            }
        )
        return 0
    if args.approve_cmd == "sign":
        priv_pem = Path(args.private_key).read_text(encoding="utf-8")
        pub_pem = Path(args.public_key).read_text(encoding="utf-8")
        role_s: Literal["author", "reviewer", "operator", "calibrator"] = args.role
        signer = TrustedSigner(
            key_id=args.key_id,
            subject_id=args.signer_id,
            role=role_s,
            public_key_pem=pub_pem,
        )
        payload = build_approval_payload(
            plan_sha256=args.plan_sha256,
            plan_id=args.plan_id,
            session_id=args.session_id,
            revision=args.revision,
            signer=signer,
        )
        signed = sign_approval(payload, priv_pem)
        _print_json({"approval": signed.model_dump(mode="json")})
        return 0
    ws = canonical_workspace_path(Path(args.workspace).resolve())
    signers = load_trust_store(ws)
    raw = parse_strict_json(Path(args.approval_json).read_bytes())
    if not isinstance(raw, dict):
        raise ValueError("Approval JSON must be an object")
    approval_obj = raw.get("approval", raw)
    rec = verify_approval(
        plan_sha256=args.plan_sha256,
        plan_id=args.plan_id,
        session_id=args.session_id,
        approval=approval_obj,
        signers=signers,
    )
    _print_json({"verified": True, "receipt": rec})
    return 0


def _cmd_runtime(args: argparse.Namespace) -> int:
    if args.runtime_cmd == "probe":
        _print_json(
            {
                "engines": [
                    p.model_dump(mode="json")
                    for p in probe_engines()
                    if p.engine in _SUPPORTED_OCI_ENGINES
                ]
            }
        )
        return 0
    lock = load_images_lock()
    image = lock.images[args.image]
    engine: EngineKind = args.engine
    probes = {p.engine: p for p in probe_engines()}
    probe = probes[engine]
    if not probe.ready or probe.binary_path is None:
        raise RuntimeError(f"OCI engine {engine!r} is not ready: {probe.detail}")
    if args.runtime_cmd == "pull":
        ref = pull_image(engine, probe.binary_path, image)
        _print_json({"pulled": ref})
    elif args.runtime_cmd == "build":
        tag = build_image(engine, probe.binary_path, image, repo_root=Path.cwd())
        _print_json({"built": tag})
    elif args.runtime_cmd == "verify":
        _print_json(verify_image(engine, probe.binary_path, image))
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    if args.verify_cmd == "manifest":
        manifest = load_calibration_manifest()
        if manifest is None:
            raise FileNotFoundError("Calibration manifest not found")
        _print_json(
            {
                "verified": True,
                "historical_only": True,
                "current_authority": False,
                "calibrator_key_id": manifest.calibrator_key_id,
                "entries": len(manifest.entries),
                "clinical_release_allowed": False,
            }
        )
        return 0
    ws = canonical_workspace_path(Path(args.workspace).resolve())
    state = ws / ".devharness-daemon"
    if args.verify_cmd == "ledger":
        db_path = state / "devharness.sqlite3"
        if not db_path.is_file():
            raise FileNotFoundError(f"Custody ledger not found: {db_path}")
        ok, count, head = CustodyLedger(db_path, read_only=True).verify_chain()
        _print_json({"verified": ok, "events": count, "head_sha256": head})
        return 0 if ok else 1
    dag_dir = state / "dag"
    if not dag_dir.is_dir():
        raise FileNotFoundError(f"ExecutionDAG directory not found: {dag_dir}")
    ok_dag, nodes = ExecutionDAG(dag_dir, read_only=True).verify_root()
    _print_json({"verified": ok_dag, "nodes": nodes})
    return 0 if ok_dag else 1


def _cmd_studio(args: argparse.Namespace) -> int:
    ws = canonical_workspace_path(Path(args.workspace).resolve())
    serve_studio(
        workspace=ws,
        host=args.host,
        port=args.port,
        read_only=True if getattr(args, "read_only", False) else None,
    )
    return 0


def _cmd_kernels(args: argparse.Namespace) -> int:
    oci_ready = any(p.ready for p in probe_engines() if p.engine in _SUPPORTED_OCI_ENGINES)
    if args.kernel_id:
        kernels = [get_kernel(str(args.kernel_id)).to_catalog_entry(oci_available=oci_ready)]
    else:
        kernels = list_kernels(oci_available=oci_ready)
    _print_json({"ok": True, "kernels": kernels, "clinical_release_allowed": False})
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Construct the unified `devharness` CLI parser."""
    parser = argparse.ArgumentParser(prog="devharness", description="DevHarness V2 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize immutable workspace custody policy")
    p_init.add_argument("--workspace", required=True)
    p_init.add_argument("--mode", required=True, choices=["public_only", "private_offline"])
    p_init.set_defaults(func=_cmd_init)

    p_mcp = sub.add_parser("mcp", help="Start STDIO MCP control plane (public_only)")
    p_mcp.add_argument("--workspace", required=True)
    p_mcp.set_defaults(func=_cmd_mcp)

    p_daemon = sub.add_parser("daemon", help="Run workspace mode lock daemon from stdin config")
    p_daemon.add_argument("--workspace", required=True)
    p_daemon.add_argument("--mode", required=True, choices=["mcp_public", "studio_offline_private"])
    p_daemon.add_argument("--oneshot", action="store_true", help="Verify lock/init and exit")
    p_daemon.set_defaults(func=_cmd_daemon)

    p_app = sub.add_parser("approve", help="Manage Ed25519 plan approvals")
    sub_app = p_app.add_subparsers(dest="approve_cmd", required=True)
    p_kg = sub_app.add_parser("keygen", help="Generate Ed25519 keypair to 0o600 private key file")
    p_kg.add_argument("--out", required=True, help="Output 0o600 path for private key PEM")
    p_kg.set_defaults(func=_cmd_approve)

    p_ta = sub_app.add_parser("trust-add", help="Register public key in workspace trust store")
    p_ta.add_argument("--workspace", required=True)
    p_ta.add_argument("--public-key", required=True)
    p_ta.add_argument("--key-id", required=True)
    p_ta.add_argument("--signer-id", required=True)
    p_ta.add_argument("--role", required=True, choices=["author", "reviewer", "operator"])
    p_ta.set_defaults(func=_cmd_approve)

    p_sign = sub_app.add_parser("sign", help="Sign an approval payload")
    p_sign.add_argument("--private-key", required=True)
    p_sign.add_argument("--public-key", required=True)
    p_sign.add_argument("--key-id", required=True)
    p_sign.add_argument("--signer-id", required=True)
    p_sign.add_argument(
        "--role", required=True, choices=["author", "reviewer", "operator", "calibrator"]
    )
    p_sign.add_argument("--plan-id", required=True)
    p_sign.add_argument("--plan-sha256", required=True)
    p_sign.add_argument("--session-id", required=True)
    p_sign.add_argument("--revision", type=int, default=1)
    p_sign.set_defaults(func=_cmd_approve)

    p_ver_app = sub_app.add_parser("verify", help="Verify an Ed25519 approval packet")
    p_ver_app.add_argument("--workspace", required=True)
    p_ver_app.add_argument("--approval-json", required=True)
    p_ver_app.add_argument("--plan-id", required=True)
    p_ver_app.add_argument("--plan-sha256", required=True)
    p_ver_app.add_argument("--session-id", required=True)
    p_ver_app.set_defaults(func=_cmd_approve)

    p_studio = sub.add_parser(
        "studio",
        help="Launch Companion Research Studio (offline interactive or read-only public report)",
    )
    p_studio.add_argument("--workspace", required=True)
    p_studio.add_argument("--host", default="127.0.0.1")
    p_studio.add_argument("--port", type=int, default=8765)
    p_studio.add_argument(
        "--read-only",
        action="store_true",
        help="Launch in read-only report mode (auto-enabled for public_only workspaces)",
    )
    p_studio.set_defaults(func=_cmd_studio)

    p_kernels = sub.add_parser("kernels", help="List Tier 1 biological kernels and calibration")
    p_kernels.add_argument("--kernel-id", default=None, help="Optional kernel_id filter")
    p_kernels.set_defaults(func=_cmd_kernels)

    p_rt = sub.add_parser("runtime", help="Manage OCI container engines and images")
    sub_rt = p_rt.add_subparsers(dest="runtime_cmd", required=True)
    sub_rt.add_parser("probe", help="Probe available OCI engines").set_defaults(func=_cmd_runtime)
    for rt_sub in ("pull", "build", "verify"):
        p_sub = sub_rt.add_parser(rt_sub, help=f"{rt_sub.title()} pinned OCI image")
        p_sub.add_argument("--engine", default="docker", choices=["docker", "podman"])
        p_sub.add_argument("--image", default="python-science", choices=["python-science"])
        p_sub.set_defaults(func=_cmd_runtime)

    p_ver = sub.add_parser("verify", help="Verify local ledger, DAG, and calibration manifests")
    sub_ver = p_ver.add_subparsers(dest="verify_cmd", required=True)
    sub_ver.add_parser("manifest", help="Verify calibration manifest signature").set_defaults(
        func=_cmd_verify
    )
    for ver_sub in ("ledger", "dag"):
        p_vs = sub_ver.add_parser(ver_sub, help=f"Verify {ver_sub}")
        p_vs.add_argument("--workspace", required=True)
        p_vs.set_defaults(func=_cmd_verify)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint (`devharness`)."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        return int(args.func(args))
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
