import json
import os
import subprocess
import sys
import time
from collections import namedtuple

import pytest

from edge_release_lab.common import LabError, read_json
from edge_release_lab.demo import UNHEALTHY
from edge_release_lab.device import Device, parse_l4t


def test_happy_path_and_idempotent_retry(lab):
    bundle = lab["build"]()
    device = lab["device"]
    assert device.install(bundle)["status"] == "installed"
    before = device.status()
    assert device.install(bundle)["status"] == "unchanged"
    assert device.status() == before
    assert before["active_target"] == before["committed"]["target"]


def test_failed_readiness_restores_previous_release(lab):
    device = lab["device"]
    device.install(lab["build"]())
    before = device.status()
    result = device.install(lab["build"](2, health=UNHEALTHY))
    assert result["status"] == "rolled_back"
    assert device.status() == before
    assert not (device.root / "journal.json").exists()
    events = (device.root / "events.jsonl").read_text()
    assert "rolled_back" in events
    assert "interrupted_update_recovered" not in events


def test_failed_first_install_leaves_no_active_release(lab):
    device = lab["device"]
    assert device.install(lab["build"](health=UNHEALTHY))["status"] == "rolled_back"
    assert device.status()["active_target"] is None
    assert device.status()["committed"]["sequence"] == 0


def test_timeout_rolls_back(lab):
    device = lab["device"]
    device.install(lab["build"]())
    result = device.install(lab["build"](2, health=b"import time; time.sleep(30)"), timeout=0.1)
    assert result["status"] == "rolled_back"
    assert device.status()["committed"]["sequence"] == 1


@pytest.mark.parametrize("constraints", [{"arch": "x86_64"}, {"l4t": "35.5.0"}])
def test_incompatible_bundle_never_activated(lab, constraints):
    with pytest.raises(LabError, match="incompatible"):
        lab["device"].install(lab["build"](**constraints))
    assert lab["device"].status()["active_target"] is None


def test_compatible_exact_l4t(lab):
    assert (
        lab["device"].install(lab["build"](arch="aarch64", l4t="36.4.0"))["status"] == "installed"
    )


def test_replay_rejected_and_equal_sequence_cannot_replace_payload(lab):
    old = lab["build"]().read_bytes()
    device = lab["device"]
    device.install(lab["build"](2))
    replay = lab["root"] / "old.bundle"
    replay.write_bytes(old)
    with pytest.raises(LabError, match="high-water"):
        device.install(replay)
    with pytest.raises(LabError, match="high-water"):
        device.install(lab["build"](2, version="9.0.0"))
    assert device.status()["committed"]["sequence"] == 2


def test_disk_full_does_not_change_current_release(lab, monkeypatch):
    device = lab["device"]
    device.install(lab["build"]())
    before = device.status()
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr("edge_release_lab.device.shutil.disk_usage", lambda _: usage(100, 99, 1))
    with pytest.raises(LabError, match="free space"):
        device.install(lab["build"](2))
    assert device.status() == before


def test_concurrent_operation_rejected(lab):
    with lab["device"].locked(), pytest.raises(LabError, match="busy"):
        Device(lab["device"].root).install(lab["build"]())


@pytest.mark.parametrize("point", ["after_activation", "after_state_write"])
def test_real_process_death_recovers_previous_commit(lab, point):
    device = lab["device"]
    device.install(lab["build"]())
    before = device.status()
    bundle = lab["build"](2)
    # A separate process exits without cleanup at a durable transaction boundary.
    script = """
import os, sys
from pathlib import Path
import edge_release_lab.device as module
device = module.Device(Path(sys.argv[1]))
if sys.argv[3] == "after_activation":
    device._health = lambda *args: os._exit(77)
else:
    original = module.write_json
    def interrupted(path, value):
        original(path, value)
        if path.name == "state.json" and value["sequence"] == 2:
            os._exit(77)
    module.write_json = interrupted
device.install(Path(sys.argv[2]))
"""
    result = subprocess.run([sys.executable, "-c", script, str(device.root), str(bundle), point])
    assert result.returncode == 77
    assert device.status()["recovery_required"] is True
    assert device.recover()["status"] == "recovered"
    assert "interrupted_update_recovered" in (device.root / "events.jsonl").read_text()
    assert device.status() == before
    assert device.recover()["status"] == "clean"
    assert device.install(bundle)["status"] == "installed"


def test_corrupt_existing_release_not_silently_reused(lab):
    device = lab["device"]
    bundle = lab["build"]()
    device.install(bundle)
    (device.root / "current/app.py").write_text("corrupted")
    with pytest.raises(LabError, match="corrupt"):
        device.install(bundle)


def test_provisioning_is_idempotent_but_identity_cannot_change(lab):
    device = lab["device"]
    assert device.provision(lab["profile"], lab["keys"] / "release.pub")["status"] == "unchanged"
    with pytest.raises(LabError, match="different identity"):
        device.provision({**lab["profile"], "device_id": "changed"}, lab["keys"] / "release.pub")


def test_physical_profile_cannot_fake_host(lab, monkeypatch):
    # Keep the mismatch deterministic even when this suite runs on a real Jetson.
    monkeypatch.setattr(
        "edge_release_lab.device.host_profile",
        lambda device_id: {
            **lab["profile"],
            "device_id": device_id,
            "arch": "x86_64",
            "l4t": None,
            "simulated": False,
        },
    )
    with pytest.raises(LabError, match="does not match"):
        Device(lab["root"] / "physical").provision(
            {**lab["profile"], "simulated": False}, lab["keys"] / "release.pub"
        )


def test_diagnostics_exclude_host_secrets(lab, monkeypatch):
    monkeypatch.setenv("SECRET_API_TOKEN", "do-not-export-this")
    lab["device"].install(lab["build"]())
    path = lab["root"] / "diagnostics.json"
    lab["device"].diagnostics(path)
    text = path.read_text()
    assert "do-not-export-this" not in text
    assert "SECRET_API_TOKEN" not in text
    assert "signing.key" not in text
    assert read_json(path)["status"]["committed"]["sequence"] == 1


def test_health_does_not_inherit_credentials(lab, monkeypatch):
    monkeypatch.setenv("SECRET_API_TOKEN", "secret")
    health = b"import os; assert 'SECRET_API_TOKEN' not in os.environ"
    assert lab["device"].install(lab["build"](health=health))["status"] == "installed"


def test_diagnostics_tail_is_bounded(lab):
    device = lab["device"]
    with (device.root / "events.jsonl").open("a") as handle:
        for index in range(2000):
            handle.write(json.dumps({"event": "test", "index": index, "padding": "x" * 80}) + "\n")
    device.diagnostics(lab["root"] / "diagnostics.json")
    report = read_json(lab["root"] / "diagnostics.json")
    assert len(report["events"]) == 100
    assert report["events"][-1]["index"] == 1999


def test_pointer_mismatch_detected_on_retry(lab):
    device = lab["device"]
    bundle = lab["build"]()
    device.install(bundle)
    os.unlink(device.root / "current")
    with pytest.raises(LabError, match="pointer"):
        device.install(bundle)


def test_l4t_parser_reads_tegra_release():
    jetpack_62 = (
        "# R36 (release), REVISION: 4.3, GCID: 38968081, BOARD: generic, "
        "EABI: aarch64, DATE: Wed Jan  8 01:49:37 UTC 2025\n"
    )
    assert parse_l4t(jetpack_62) == "36.4.3"
    assert (
        parse_l4t("# R35 (release), REVISION: 4.1, GCID: 1, BOARD: t186ref, EABI: aarch64, DATE: x")
        == "35.4.1"
    )
    assert parse_l4t("not a jetson\n") is None


def test_readiness_imports_payload_without_shadowing_stdlib(lab):
    (lab["source"] / "json.py").write_text("raise RuntimeError('shadowed')\n")
    health = b'import json, app\nassert json.dumps({"ok": True}) == \'{"ok": true}\'\n'
    device = lab["device"]
    assert device.install(lab["build"](health=health))["status"] == "installed"
    release = device.root / device.status()["active_target"]
    assert list(release.rglob("*.pyc")) == []
    assert not (release / "__pycache__").exists()


def test_readiness_timeout_kills_child_processes(lab):
    marker = lab["root"] / "child-survived"
    health = (
        "import os, time\n"
        "from pathlib import Path\n"
        "if os.fork() == 0:\n"
        "    time.sleep(1.0)\n"
        f"    Path({str(marker)!r}).write_text('alive')\n"
        "    os._exit(0)\n"
        "time.sleep(30)\n"
    ).encode()
    device = lab["device"]
    device.install(lab["build"]())
    result = device.install(lab["build"](2, health=health), timeout=0.2)
    assert result["status"] == "rolled_back"
    deadline = time.time() + 1.4
    while time.time() < deadline and not marker.exists():
        time.sleep(0.05)
    assert not marker.exists()


def test_rollback_detects_corrupted_previous_release(lab):
    device = lab["device"]
    device.install(lab["build"]())
    previous = device.status()["committed"]["target"]
    health = f"""
from pathlib import Path
previous = Path("../..") / {previous!r}
(previous / "app.py").write_bytes(b"corrupted")
(previous / "health.py").write_bytes(b"print('ok')\\n")
raise SystemExit(1)
""".encode()
    result = device.install(lab["build"](2, health=health))
    assert result["status"] == "rollback_unhealthy"
    assert device.status()["committed"]["sequence"] == 1
    assert (device.root / "current" / "app.py").read_bytes() == b"corrupted"
    assert "interrupted_update_recovered" not in (device.root / "events.jsonl").read_text()


def test_incomplete_stage_is_reaped_on_next_update(lab):
    device = lab["device"]
    stale = device.root / "releases" / ".stage-leftover"
    stale.mkdir()
    (stale / "partial").write_text("x")
    device.status()
    assert stale.exists()
    device.install(lab["build"]())
    assert not stale.exists()


def test_event_log_rotates(lab, monkeypatch):
    monkeypatch.setattr("edge_release_lab.device.MAX_EVENT_BYTES", 4096)
    monkeypatch.setattr("edge_release_lab.device.EVENT_TAIL_BYTES", 2048)
    device = lab["device"]
    for index in range(200):
        device.event("noise", index=index, padding="x" * 80)
    assert (device.root / "events.jsonl").stat().st_size <= 4096
    last = json.loads((device.root / "events.jsonl").read_text().splitlines()[-1])
    assert last["index"] == 199
