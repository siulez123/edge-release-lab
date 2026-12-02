"""Durable local writes and strict JSON shared by release and device tools."""

import json
import os
import tempfile
from pathlib import Path


class LabError(Exception):
    """An expected, actionable operator error."""


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _unique_pairs(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise LabError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(name: str) -> None:
    raise LabError(f"JSON constant not allowed: {name}")


def parse_json(data: bytes) -> dict:
    try:
        value = json.loads(data, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
    except LabError:
        raise
    except (ValueError, UnicodeError) as exc:
        raise LabError("invalid JSON") from exc
    if not isinstance(value, dict):
        raise LabError("JSON object required")
    return value


def read_json(path: Path) -> dict:
    return parse_json(path.read_bytes())


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        sync_dir(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_json(path: Path, value: object) -> None:
    atomic_write(path, canonical(value) + b"\n")
