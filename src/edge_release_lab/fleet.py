"""Sequential canary gate with explicit offline deferrals; no transport required."""

from pathlib import Path

from .common import LabError, read_json, write_json
from .device import Device


def campaign(inventory: Path, bundle: Path, output: Path, canaries: int = 1) -> dict:
    devices = read_json(inventory).get("devices")
    if not isinstance(devices, list) or not devices:
        raise LabError("inventory must contain a non-empty devices array")
    if type(canaries) is not int or not 1 <= canaries <= len(devices):
        raise LabError("invalid canary count")
    roots = set()
    for item in devices:
        if not isinstance(item, dict) or set(item) != {"root", "online"}:
            raise LabError("each device requires root and online fields")
        if not isinstance(item["root"], str) or type(item["online"]) is not bool:
            raise LabError("invalid device entry")
        root = (inventory.parent / item["root"]).resolve()
        if root in roots:
            raise LabError("duplicate device root in inventory")
        roots.add(root)
    report = {"status": "running", "canaries": canaries, "results": []}
    write_json(output, report)
    halted = False
    for index, item in enumerate(devices):
        wave = "canary" if index < canaries else "fleet"
        result = {"device": item["root"], "wave": wave}
        if halted:
            result["status"] = "not_attempted"
        elif not item["online"]:
            result["status"] = "deferred_offline"
            # An unavailable canary is not evidence that promotion is safe.
            if wave == "canary":
                halted = True
        else:
            try:
                result.update(Device(inventory.parent / item["root"]).install(bundle))
            except (LabError, OSError) as exc:
                result.update(status="rejected", reason=str(exc))
            if result["status"] not in ("installed", "unchanged"):
                halted = True
        report["results"].append(result)
        write_json(output, report)
    deferred = any(row["status"] == "deferred_offline" for row in report["results"])
    report["status"] = "halted" if halted else "pending_offline" if deferred else "completed"
    write_json(output, report)
    return report
