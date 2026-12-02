"""Machine-readable CLI. Exit 2 = rejection/failure; 3 = offline work outstanding."""

import argparse
import json
import sys
from pathlib import Path

from .bundle import build_bundle, generate_keys, verify_bundle
from .common import LabError, read_json
from .demo import run_demo
from .device import Device, host_profile
from .fleet import campaign


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="Signed edge application release lab")
    sub = root.add_subparsers(dest="command", required=True)
    keys = sub.add_parser(
        "keygen", help="create local demo signing keys; never commit private keys"
    )
    keys.add_argument("--out", type=Path, required=True)
    build = sub.add_parser("build", help="create a deterministic signed bundle")
    build.add_argument("--source", type=Path, required=True)
    build.add_argument("--out", type=Path, required=True)
    build.add_argument("--key", type=Path, required=True)
    build.add_argument("--version", required=True)
    build.add_argument("--sequence", type=int, required=True)
    build.add_argument("--arch", choices=["portable", "aarch64", "x86_64"], default="portable")
    build.add_argument("--l4t")
    verify = sub.add_parser("verify", help="verify bundle without executing it")
    verify.add_argument("--bundle", type=Path, required=True)
    verify.add_argument("--public-key", type=Path, required=True)
    probe = sub.add_parser("probe", help="read host architecture, OS and L4T; no writes")
    probe.add_argument("--device-id", required=True)
    provision = sub.add_parser("provision", help="initialize trusted local device state")
    provision.add_argument("--device", type=Path, required=True)
    provision.add_argument("--profile", type=Path, required=True)
    provision.add_argument("--public-key", type=Path, required=True)
    install = sub.add_parser(
        "install", help="verify, activate, health-check and commit or roll back"
    )
    install.add_argument("--device", type=Path, required=True)
    install.add_argument("--bundle", type=Path, required=True)
    install.add_argument("--timeout", type=float, default=5)
    for name in ("status", "recover", "diagnostics"):
        command = sub.add_parser(name)
        command.add_argument("--device", type=Path, required=True)
        if name == "diagnostics":
            command.add_argument("--out", type=Path, required=True)
    fleet = sub.add_parser("campaign", help="update canaries first; halt on first failure")
    fleet.add_argument("--inventory", type=Path, required=True)
    fleet.add_argument("--bundle", type=Path, required=True)
    fleet.add_argument("--out", type=Path, required=True)
    fleet.add_argument("--canaries", type=int, default=1)
    demo = sub.add_parser("demo", help="run failure scenarios and generate an HTML evidence report")
    demo.add_argument("--workdir", type=Path, default=Path(".lab/demo"))
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        match args.command:
            case "keygen":
                result = generate_keys(args.out)
            case "build":
                result = build_bundle(
                    args.source,
                    args.out,
                    args.key,
                    args.version,
                    args.sequence,
                    args.arch,
                    args.l4t,
                )
            case "verify":
                result = {
                    "status": "verified",
                    "manifest": verify_bundle(args.bundle, args.public_key).manifest,
                }
            case "probe":
                result = host_profile(args.device_id)
            case "provision":
                result = Device(args.device).provision(read_json(args.profile), args.public_key)
            case "install":
                result = Device(args.device).install(args.bundle, args.timeout)
            case "status":
                result = Device(args.device).status()
            case "recover":
                result = Device(args.device).recover()
            case "diagnostics":
                result = Device(args.device).diagnostics(args.out)
            case "campaign":
                result = campaign(args.inventory, args.bundle, args.out, args.canaries)
            case "demo":
                result = run_demo(args.workdir)
        print(json.dumps(result, indent=2, sort_keys=True))
        if result.get("status") in ("halted", "rolled_back", "rollback_unhealthy"):
            return 2
        if result.get("status") == "pending_offline":
            return 3
        return 0
    except (LabError, OSError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
