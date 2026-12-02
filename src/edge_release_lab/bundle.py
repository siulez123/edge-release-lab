"""Deterministic, bounded, signed bundles. Never calls tar.extract/extractall."""

import hashlib
import io
import re
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .common import LabError, atomic_write, canonical, parse_json

MAX_BUNDLE = 16 * 1024 * 1024
MAX_FILE = 4 * 1024 * 1024
MAX_FILES = 128
PRODUCT = "edge-telemetry-demo"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_name(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(
        name
        and len(name) <= 180
        and not path.is_absolute()
        and path.as_posix() == name
        and all(part not in (".", "..") for part in path.parts)
        and re.fullmatch(r"[a-zA-Z0-9_./-]+", name)
    )


def generate_keys(directory: Path) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    private, public = directory / "signing.key", directory / "release.pub"
    if private.exists() or public.exists():
        raise LabError("key files already exist; refusing to overwrite")
    key = Ed25519PrivateKey.generate()
    atomic_write(private, key.private_bytes_raw(), mode=0o600)
    atomic_write(public, key.public_key().public_bytes_raw(), mode=0o644)
    return {"private_key": str(private), "public_key": str(public)}


def load_private(path: Path) -> Ed25519PrivateKey:
    try:
        return Ed25519PrivateKey.from_private_bytes(path.read_bytes())
    except ValueError as exc:
        raise LabError("expected a raw 32-byte Ed25519 private key") from exc


def public_key_id(key: Ed25519PublicKey) -> str:
    return digest(key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))


def validate_manifest(manifest: dict) -> None:
    required = {"schema", "product", "version", "sequence", "compatibility", "files", "key_id"}
    if set(manifest) != required or manifest["schema"] != 1:
        raise LabError("unsupported manifest schema")
    if manifest["product"] != PRODUCT:
        raise LabError("wrong product")
    if not isinstance(manifest["version"], str) or not re.fullmatch(
        r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", manifest["version"]
    ):
        raise LabError("version must be MAJOR.MINOR.PATCH")
    if type(manifest["sequence"]) is not int or manifest["sequence"] < 1:
        raise LabError("sequence must be a positive integer")
    compatibility = manifest["compatibility"]
    if not isinstance(compatibility, dict) or set(compatibility) != {"arch", "os", "l4t"}:
        raise LabError("invalid compatibility constraints")
    if compatibility["arch"] not in ("portable", "aarch64", "x86_64"):
        raise LabError("unsupported architecture")
    if compatibility["os"] != "linux":
        raise LabError("only Linux targets supported")
    if compatibility["l4t"] is not None and (
        not isinstance(compatibility["l4t"], str)
        or not re.fullmatch(r"\d+\.\d+\.\d+", compatibility["l4t"])
    ):
        raise LabError("L4T must be an exact version or null")
    if not isinstance(manifest["key_id"], str) or not re.fullmatch(
        r"[0-9a-f]{64}", manifest["key_id"]
    ):
        raise LabError("invalid signing key identifier")
    files = manifest["files"]
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES:
        raise LabError("invalid file inventory")
    if "health.py" not in files:
        raise LabError("payload must contain health.py")
    for name, entry in files.items():
        if not safe_name(name) or not isinstance(entry, dict):
            raise LabError("unsafe payload path or invalid file metadata")
        if set(entry) != {"sha256", "size", "mode"}:
            raise LabError("invalid file metadata")
        if type(entry["size"]) is not int or not 0 <= entry["size"] <= MAX_FILE:
            raise LabError("invalid file size")
        if entry["mode"] not in (0o644, 0o755):
            raise LabError("invalid file mode")
        if not isinstance(entry["sha256"], str) or not re.fullmatch(
            r"[0-9a-f]{64}", entry["sha256"]
        ):
            raise LabError("invalid file digest")
    folded: set[str] = set()
    for name in files:
        key = name.casefold()
        if key in folded:
            raise LabError("payload paths collide on case-insensitive filesystems")
        folded.add(key)
        if any(str(parent) in files for parent in PurePosixPath(name).parents):
            raise LabError("file/directory path collision")


def _archive(entries: dict[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, data in sorted(entries.items()):
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o644
            member.mtime = 0
            archive.addfile(member, io.BytesIO(data))
    return stream.getvalue()


def build_bundle(
    source: Path,
    output: Path,
    private_key: Path,
    version: str,
    sequence: int,
    arch: str = "portable",
    l4t: str | None = None,
) -> dict:
    if not source.is_dir() or source.is_symlink():
        raise LabError("source must be a real directory")
    key = load_private(private_key)
    files, payload = {}, {}
    for path in sorted(source.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise LabError("symlinks and special files are not permitted")
        if path.is_dir():
            continue
        name = path.relative_to(source).as_posix()
        if not safe_name(name) or path.stat().st_size > MAX_FILE:
            raise LabError("unsafe filename or oversized input")
        data = path.read_bytes()
        files[name] = {"sha256": digest(data), "size": len(data), "mode": 0o644}
        payload[f"payload/{name}"] = data
        if len(files) > MAX_FILES or sum(len(item) for item in payload.values()) > MAX_BUNDLE:
            raise LabError("payload too large")
    manifest = {
        "schema": 1,
        "product": PRODUCT,
        "version": version,
        "sequence": sequence,
        "compatibility": {"arch": arch, "os": "linux", "l4t": l4t},
        "files": files,
        "key_id": public_key_id(key.public_key()),
    }
    validate_manifest(manifest)
    raw = canonical(manifest)
    try:
        data = _archive({**payload, "manifest.json": raw, "manifest.sig": key.sign(raw)})
    except (tarfile.TarError, ValueError) as exc:
        raise LabError("payload path exceeds the USTAR archive limits") from exc
    if len(data) > MAX_BUNDLE:
        raise LabError("bundle too large")
    atomic_write(output, data, mode=0o644)
    return {"bundle": str(output), "sha256": digest(data), "manifest": manifest}


@dataclass(frozen=True)
class VerifiedBundle:
    manifest: dict
    files: dict[str, bytes]
    manifest_digest: str


def verify_bundle(path: Path, public_key: Path) -> VerifiedBundle:
    # Read exactly once with a bound: checks and installation consume the same bytes.
    with path.open("rb") as handle:
        data = handle.read(MAX_BUNDLE + 1)
    if len(data) > MAX_BUNDLE:
        raise LabError("bundle exceeds size limit")
    entries = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            for member in archive:
                if (
                    not member.isfile()
                    or not safe_name(member.name)
                    or member.name in entries
                    or member.size > MAX_FILE
                    or member.size < 0
                    or member.pax_headers
                    or member.sparse is not None
                    or len(entries) >= MAX_FILES + 2
                ):
                    raise LabError("unsafe, duplicate, oversized, or unsupported archive entry")
                handle = archive.extractfile(member)
                if handle is None:
                    raise LabError("unreadable archive entry")
                entries[member.name] = handle.read(MAX_FILE + 1)
    except (tarfile.TarError, EOFError, ValueError) as exc:
        raise LabError("invalid uncompressed tar bundle") from exc
    if not {"manifest.json", "manifest.sig"} <= entries.keys():
        raise LabError("missing manifest or signature")
    try:
        key = Ed25519PublicKey.from_public_bytes(public_key.read_bytes())
        key.verify(entries["manifest.sig"], entries["manifest.json"])
    except (ValueError, InvalidSignature) as exc:
        raise LabError("signature verification failed") from exc
    manifest = parse_json(entries["manifest.json"])
    validate_manifest(manifest)
    if manifest["key_id"] != public_key_id(key):
        raise LabError("signing key identifier mismatch")
    expected = {f"payload/{name}" for name in manifest["files"]}
    if set(entries) != expected | {"manifest.json", "manifest.sig"}:
        raise LabError("archive inventory does not match signed manifest")
    files = {}
    for name, metadata in manifest["files"].items():
        content = entries[f"payload/{name}"]
        if len(content) != metadata["size"] or digest(content) != metadata["sha256"]:
            raise LabError(f"payload integrity check failed: {name}")
        files[name] = content
    return VerifiedBundle(manifest, files, digest(entries["manifest.json"]))
