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
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .bundle import PRODUCT, VerifiedBundle, digest, validate_manifest, verify_bundle
from .common import LabError, atomic_write, canonical, parse_json, read_json, sync_dir, write_json

# Isolated Python ignores PYTHON* environment variables, so bytecode suppression
# is set in the launcher itself. The payload directory is appended, not prepended,
# so a file such as json.py cannot shadow the standard library.
_HEALTH_LAUNCHER = """\
import pathlib, sys
sys.dont_write_bytecode = True
sys.path[:] = [item for item in sys.path if item not in ("", ".")]
release = pathlib.Path(sys.argv[1]).resolve()
script = release / "health.py"
sys.path.append(str(release))
globals_dict = {"__name__": "__main__", "__file__": str(script), "__package__": None}
exec(compile(script.read_bytes(), str(script), "exec"), globals_dict)
"""
MAX_EVENT_BYTES = 256 * 1024
EVENT_TAIL_BYTES = 128 * 1024
_L4T_RELEASE = re.compile(r"R(\d+)\s+\(release\),\s*REVISION:\s*(\d+)\.(\d+)")


def _kill_process_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def parse_l4t(text: str) -> str | None:
    """Map NVIDIA `/etc/nv_tegra_release` text to MAJOR.MINOR.PATCH."""
    match = _L4T_RELEASE.search(text)
    if not match:
        return None
    return f"{match[1]}.{match[2]}.{match[3]}"


def host_profile(device_id: str) -> dict:
    l4t_file = Path("/etc/nv_tegra_release")
    l4t = (
        parse_l4t(l4t_file.read_text(encoding="utf-8", errors="replace"))
        if l4t_file.is_file()
        else None
    )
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
        path = self.root / "events.jsonl"
        with path.open("ab") as handle:
            handle.write((json.dumps(record, sort_keys=True) + "\n").encode())
            handle.flush()
            os.fsync(handle.fileno())
            size = handle.tell()
        if size > MAX_EVENT_BYTES:
            self._rotate_events(path)

    def _rotate_events(self, path: Path) -> None:
        data = path.read_bytes()
        if len(data) <= EVENT_TAIL_BYTES:
            return
        tail = data[-EVENT_TAIL_BYTES:]
        newline = tail.find(b"\n")
        if newline != -1:
            tail = tail[newline + 1 :]
        atomic_write(path, tail, mode=0o600)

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
        if not re.fullmatch(r"releases/[0-9a-f]{64}", target):
            return False
        release = self.root / target
        try:
            process = subprocess.Popen(
                [sys.executable, "-I", "-c", _HEALTH_LAUNCHER, str(release)],
                cwd=release,
                env={"PATH": os.defpath, "LANG": "C"},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            return False
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_process_group(process.pid)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                return False
        return process.returncode == 0

    def _reap_incomplete(self) -> None:
        releases = self.root / "releases"
        if releases.is_dir():
            for child in releases.iterdir():
                if child.name.startswith(".stage-"):
                    shutil.rmtree(child)
        leftover = self.root / ".current-next"
        if leftover.is_symlink() or leftover.exists():
            leftover.unlink()

    @staticmethod
    def _check_state(state: dict) -> None:
        if not isinstance(state, dict) or set(state) != {
            "manifest_digest",
            "sequence",
            "target",
            "version",
        }:
            raise LabError("invalid release state")
        if type(state["sequence"]) is not int or state["sequence"] < 0:
            raise LabError("invalid release state")
        version, digest_hex, target = state["version"], state["manifest_digest"], state["target"]
        if target is None:
            if version is not None or digest_hex is not None or state["sequence"] != 0:
                raise LabError("invalid release state")
            return
        if (
            not isinstance(version, str)
            or not isinstance(digest_hex, str)
            or not isinstance(target, str)
            or state["sequence"] < 1
            or not re.fullmatch(r"[0-9a-f]{64}", digest_hex)
            or target != f"releases/{digest_hex}"
        ):
            raise LabError("invalid release state")

    def _read_journal(self) -> dict | None:
        journal = self.root / "journal.json"
        if journal.is_symlink() or (journal.exists() and not journal.is_file()):
            raise LabError("invalid update journal")
        if not journal.is_file():
            return None
        pending = read_json(journal)
        if (
            not isinstance(pending, dict)
            or set(pending) != {"candidate", "previous"}
            or not isinstance(pending["candidate"], dict)
            or not isinstance(pending["previous"], dict)
        ):
            raise LabError("invalid update journal")
        self._check_state(pending["previous"])
        return pending

    def _clear_journal(self) -> None:
        (self.root / "journal.json").unlink(missing_ok=True)
        sync_dir(self.root)

    def _recover(self) -> bool:
        pending = self._read_journal()
        if pending is None:
            return False
        previous = pending["previous"]
        candidate_version = pending["candidate"].get("version")
        self._switch(previous["target"])
        write_json(self.root / "state.json", previous)
        self.event(
            "interrupted_update_recovered",
            candidate=candidate_version if isinstance(candidate_version, str) else None,
        )
        self._clear_journal()
        return True

    def recover(self) -> dict:
        with self.locked():
            self.profile()
            self._reap_incomplete()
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
            self._store_manifest(bundle)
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
            self._store_manifest(bundle)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        return target

    def _store_manifest(self, bundle: VerifiedBundle) -> None:
        raw = canonical(bundle.manifest)
        if digest(raw) != bundle.manifest_digest:
            raise LabError("manifest digest mismatch")
        path = self.root / "manifests" / f"{bundle.manifest_digest}.json"
        if path.exists():
            if path.is_symlink() or not path.is_file() or path.read_bytes() != raw:
                raise LabError("stored manifest does not match signed manifest")
            return
        atomic_write(path, raw, mode=0o644)

    def _verify_release(self, target: str, manifest_digest: str) -> None:
        if target != f"releases/{manifest_digest}":
            raise LabError("release target does not match its manifest")
        manifest_path = self.root / "manifests" / f"{manifest_digest}.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise LabError("staged release is missing its signed manifest")
        raw = manifest_path.read_bytes()
        if digest(raw) != manifest_digest:
            raise LabError("stored manifest failed integrity check")
        manifest = parse_json(raw)
        validate_manifest(manifest)
        destination = self.root / target
        if destination.is_symlink() or not destination.is_dir():
            raise LabError("staged release directory missing")
        found = set()
        for child in destination.rglob("*"):
            if child.is_symlink() or not (child.is_file() or child.is_dir()):
                raise LabError("staged release contains a symlink or special file")
            if child.is_dir():
                continue
            name = child.relative_to(destination).as_posix()
            metadata = manifest["files"].get(name)
            if metadata is None:
                raise LabError(f"unexpected file in staged release: {name}")
            content = child.read_bytes()
            if len(content) != metadata["size"] or digest(content) != metadata["sha256"]:
                raise LabError(f"staged release integrity check failed: {name}")
            if (child.stat().st_mode & 0o777) != metadata["mode"]:
                raise LabError(f"staged release mode changed: {name}")
            found.add(name)
        if found != set(manifest["files"]):
            raise LabError("staged release inventory changed")

    def _previous_ok(self, previous: dict, timeout: float) -> bool:
        if previous["target"] is None:
            return True
        try:
            self._verify_release(previous["target"], previous["manifest_digest"])
        except LabError:
            return False
        return self._health(previous["target"], timeout)

    def install(self, path: Path, timeout: float = 5.0) -> dict:
        if not 0 < timeout <= 60:
            raise LabError("health timeout must be > 0 and <= 60 seconds")
        with self.locked():
            profile = self.profile()
            self._reap_incomplete()
            self._recover()
            try:
                bundle = verify_bundle(path, self.root / "release.pub")
                self._compatible(bundle, profile)
                previous = read_json(self.root / "state.json")
                self._check_state(previous)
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
                    self._switch(previous["target"])
                    write_json(self.root / "state.json", previous)
                    self._clear_journal()
                    status = (
                        "rolled_back"
                        if self._previous_ok(previous, timeout)
                        else "rollback_unhealthy"
                    )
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
