"""Application-level transactions on a local POSIX filesystem.

The device root, trust anchor and updater are trusted administrator-owned inputs.
An untrusted bundle is verified before any payload is written or executed.
"""

import fcntl
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .bundle import PRODUCT, VerifiedBundle, digest, verify_bundle
from .common import LabError, atomic_write, read_json, sync_dir, write_json


def host_profile(device_id: str) -> dict:
    l4t_file = Path("/etc/nv_tegra_release")
    l4t = None
    if l4t_file.exists():
        match = re.search(r"R(\d+).*REVISION:\s*(\d+\.\d+)", l4t_file.read_text())
        if match:
            l4t = f"{match[1]}.{match[2]}"
    return {
        "device_id": device_id,
        "arch": platform.machine(),
        "os": platform.system().lower(),
        "l4t": l4t,
        "simulated": False,
    }


def validate_profile(profile: dict) -> None:
    if set(profile) != {"device_id", "arch", "os", "l4t", "simulated"}:
        raise LabError("invalid device profile fields")
    if not isinstance(profile["device_id"], str) or not re.fullmatch(
        r"[a-zA-Z0-9_-]{1,64}", profile["device_id"]
    ):
        raise LabError("invalid device ID")
    if profile["arch"] not in ("x86_64", "aarch64") or profile["os"] != "linux":
        raise LabError("device must report Linux x86_64 or aarch64")
    if type(profile["simulated"]) is not bool:
        raise LabError("simulated must be boolean")
    if profile["l4t"] is not None and (
        not isinstance(profile["l4t"], str) or not re.fullmatch(r"\d+\.\d+\.\d+", profile["l4t"])
    ):
        raise LabError("invalid L4T version")


class Device:
    def __init__(self, root: Path):
        self.root = root.resolve()

    @contextmanager
    def locked(self):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (self.root / "update.lock").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise LabError("device busy: another operation holds the update lock") from exc
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def provision(self, profile: dict, public_key: Path) -> dict:
        validate_profile(profile)
        if not profile["simulated"] and profile != host_profile(profile["device_id"]):
            raise LabError("physical device profile does not match this host")
        key = public_key.read_bytes()
        if len(key) != 32:
            raise LabError("expected a raw 32-byte Ed25519 public key")
        with self.locked():
            path = self.root / "profile.json"
            if path.exists():
                if read_json(path) != profile or (self.root / "release.pub").read_bytes() != key:
                    raise LabError("device already provisioned with different identity or trust")
                return {"status": "unchanged", "device_id": profile["device_id"]}
            (self.root / "releases").mkdir(exist_ok=True)
            atomic_write(self.root / "release.pub", key, mode=0o644)
            write_json(self.root / "state.json", self.empty_state())
            write_json(path, profile)  # Written last: provisioning commit marker.
            self.event("provisioned", device_id=profile["device_id"])
            return {"status": "provisioned", "device_id": profile["device_id"]}

    @staticmethod
    def empty_state() -> dict:
        return {"version": None, "sequence": 0, "manifest_digest": None, "target": None}

    def profile(self) -> dict:
        if not (self.root / "profile.json").exists():
            raise LabError("device not provisioned")
        profile = read_json(self.root / "profile.json")
        validate_profile(profile)
        return profile

    def event(self, event: str, **fields) -> None:
        # Structured allowlist at call sites: no environment, keys, or payload output.
        record = {"time_ns": time.time_ns(), "event": event, **fields}
        with (self.root / "events.jsonl").open("a") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _switch(self, target: str | None) -> None:
        active = self.root / "current"
        temporary = self.root / ".current-next"
        temporary.unlink(missing_ok=True)
        if target is None:
            active.unlink(missing_ok=True)
        else:
            if not re.fullmatch(r"releases/[0-9a-f]{64}", target):
                raise LabError("invalid stored release target")
            temporary.symlink_to(target)
            os.replace(temporary, active)
        sync_dir(self.root)

    def _health(self, target: str, timeout: float) -> bool:
        try:
            result = subprocess.run(
                [sys.executable, "-I", str(self.root / target / "health.py")],
                cwd=self.root / target,
                env={"PATH": os.defpath, "LANG": "C", "PYTHONDONTWRITEBYTECODE": "1"},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
            return result.returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            return False

    def _recover(self) -> bool:
        journal = self.root / "journal.json"
        if not journal.exists():
            return False
        pending = read_json(journal)
        self._switch(pending["previous"]["target"])
        write_json(self.root / "state.json", pending["previous"])
        self.event("interrupted_update_recovered", candidate=pending["candidate"]["version"])
        journal.unlink()
        sync_dir(self.root)
        return True

    def recover(self) -> dict:
        with self.locked():
            self.profile()
            recovered = self._recover()
            return {"status": "recovered" if recovered else "clean", **self._status()}

    def _compatible(self, bundle: VerifiedBundle, profile: dict) -> None:
        if not profile["simulated"] and profile != host_profile(profile["device_id"]):
            raise LabError("host compatibility changed since provisioning")
        required = bundle.manifest["compatibility"]
        if required["os"] != profile["os"]:
            raise LabError("incompatible OS")
        if required["arch"] not in ("portable", profile["arch"]):
            raise LabError("incompatible architecture")
        if required["l4t"] is not None and required["l4t"] != profile["l4t"]:
            raise LabError("incompatible L4T version")

    def _stage(self, bundle: VerifiedBundle) -> str:
        target = f"releases/{bundle.manifest_digest}"
        destination = self.root / target
        if destination.exists():
            # Retrying a previously failed release must not trust the old staged copy.
            for name, content in bundle.files.items():
                path = destination / name
                if path.is_symlink() or not path.is_file() or path.read_bytes() != content:
                    raise LabError("existing staged release is corrupt; inspect device storage")
            existing = {
                p.relative_to(destination).as_posix()
                for p in destination.rglob("*")
                if not p.is_dir()
            }
            if existing != set(bundle.files):
                raise LabError("existing staged release inventory changed")
            return target
        size = sum(len(data) for data in bundle.files.values())
        if shutil.disk_usage(self.root).free < size + 1024 * 1024:
            raise LabError("insufficient free space for candidate and reserve")
        temporary = Path(tempfile.mkdtemp(prefix=".stage-", dir=self.root / "releases"))
        try:
            for name, content in bundle.files.items():
                atomic_write(temporary / name, content, mode=bundle.manifest["files"][name]["mode"])
            # Flush every directory entry before making the tree visible.
            directories = [p for p in temporary.rglob("*") if p.is_dir()]
            for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True):
                sync_dir(directory)
            sync_dir(temporary)
            os.replace(temporary, destination)
            sync_dir(destination.parent)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        return target

    def install(self, path: Path, timeout: float = 5.0) -> dict:
        if not 0 < timeout <= 60:
            raise LabError("health timeout must be > 0 and <= 60 seconds")
        with self.locked():
            profile = self.profile()
            self._recover()
            try:
                bundle = verify_bundle(path, self.root / "release.pub")
                self._compatible(bundle, profile)
                previous = read_json(self.root / "state.json")
                if bundle.manifest_digest == previous["manifest_digest"]:
                    self._stage(bundle)  # Validate the existing files, even for a no-op.
                    if self._status()["active_target"] != previous["target"]:
                        raise LabError("active pointer differs from committed state")
                    if not self._health(previous["target"], timeout):
                        raise LabError("current release failed health verification")
                    return {"status": "unchanged", "version": previous["version"]}
                if bundle.manifest["sequence"] <= previous["sequence"]:
                    raise LabError("release sequence must exceed committed high-water mark")
                target = self._stage(bundle)
                candidate = {
                    "version": bundle.manifest["version"],
                    "sequence": bundle.manifest["sequence"],
                    "manifest_digest": bundle.manifest_digest,
                    "target": target,
                }
                write_json(
                    self.root / "journal.json", {"previous": previous, "candidate": candidate}
                )
                self._switch(target)
                self.event("candidate_activated", version=candidate["version"])
                if not self._health(target, timeout):
                    self._recover()
                    previous_healthy = previous["target"] is None or self._health(
                        previous["target"], timeout
                    )
                    status = "rolled_back" if previous_healthy else "rollback_unhealthy"
                    self.event(
                        status,
                        rejected_version=candidate["version"],
                        restored_version=previous["version"],
                    )
                    return {
                        "status": status,
                        "version": previous["version"],
                        "rejected_version": candidate["version"],
                    }
                write_json(self.root / "state.json", candidate)
                (self.root / "journal.json").unlink()
                sync_dir(self.root)  # Transaction committed only when journal deletion is durable.
                self.event(
                    "committed", version=candidate["version"], sequence=candidate["sequence"]
                )
                return {"status": "installed", "version": candidate["version"]}
            except LabError as exc:
                self.event("update_rejected", reason=str(exc))
                raise

    def _status(self) -> dict:
        active = self.root / "current"
        return {
            "device_id": self.profile()["device_id"],
            "committed": read_json(self.root / "state.json"),
            "active_target": os.readlink(active) if active.is_symlink() else None,
            "recovery_required": (self.root / "journal.json").exists(),
        }

    def status(self) -> dict:
        with self.locked():
            return self._status()

    def diagnostics(self, output: Path) -> dict:
        with self.locked():
            status = self._status()
            events_path = self.root / "events.jsonl"
            # Bounded tail; discard a partial first line after seeking.
            with events_path.open("rb") as handle:
                length = handle.seek(0, os.SEEK_END)
                handle.seek(max(0, length - 64 * 1024))
                if length > 64 * 1024:
                    handle.readline()
                events = [json.loads(line) for line in handle if line.strip()][-100:]
            report = {
                "schema": 1,
                "product": PRODUCT,
                "status": status,
                "profile": self.profile(),
                "free_bytes": shutil.disk_usage(self.root).free,
                "trust_key_sha256": digest((self.root / "release.pub").read_bytes()),
                "events": events,
            }
            write_json(output, report)
            return {"diagnostics": str(output), "events": len(events)}
