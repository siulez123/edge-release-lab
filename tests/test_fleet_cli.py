import json
import subprocess
import sys

import pytest

from edge_release_lab.common import LabError, write_json
from edge_release_lab.demo import UNHEALTHY, run_demo
from edge_release_lab.device import Device
from edge_release_lab.fleet import campaign


def inventory(lab, online=(True, True, True)):
    for index in range(3):
        Device(lab["root"] / f"device-{index}").provision(
            {**lab["profile"], "device_id": f"device-{index}"}, lab["keys"] / "release.pub"
        )
    path = lab["root"] / "inventory.json"
    write_json(
        path,
        {"devices": [{"root": f"device-{i}", "online": status} for i, status in enumerate(online)]},
    )
    return path


def test_failed_canary_never_touches_remaining_fleet(lab):
    result = campaign(inventory(lab), lab["build"](health=UNHEALTHY), lab["root"] / "report.json")
    assert result["status"] == "halted"
    assert [r["status"] for r in result["results"]] == [
        "rolled_back",
        "not_attempted",
        "not_attempted",
    ]
    assert Device(lab["root"] / "device-1").status()["committed"]["sequence"] == 0


def test_offline_canary_blocks_promotion(lab):
    result = campaign(
        inventory(lab, (False, True, True)), lab["build"](), lab["root"] / "report.json"
    )
    assert result["status"] == "halted"
    assert result["results"][1]["status"] == "not_attempted"


def test_offline_fleet_resumes_without_reinstalling_healthy_devices(lab):
    bundle = lab["build"]()
    report_path = lab["root"] / "report.json"
    result = campaign(inventory(lab, (True, True, False)), bundle, report_path)
    assert result["status"] == "pending_offline"
    assert result["results"][2]["status"] == "deferred_offline"
    resumed = campaign(inventory(lab), bundle, report_path)
    assert resumed["status"] == "completed"
    assert [r["status"] for r in resumed["results"]] == ["unchanged", "unchanged", "installed"]


def test_duplicate_inventory_rejected_before_updates(lab):
    path = lab["root"] / "inventory.json"
    write_json(path, {"devices": [{"root": "device", "online": True}] * 2})
    with pytest.raises(LabError, match="duplicate"):
        campaign(path, lab["build"](), lab["root"] / "report.json")
    assert lab["device"].status()["active_target"] is None


def test_full_demo_runs_and_html_is_self_contained(tmp_path):
    result = run_demo(tmp_path / "demo")
    assert result["status"] == "passed"
    assert result["scenarios"] == 13
    html = (tmp_path / "demo/report.html").read_text()
    assert "SCENARIO_ROWS" not in html
    assert "<script" not in html
    assert "13" in html


def test_cli_returns_structured_error_without_traceback(lab):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "edge_release_lab.cli",
            "install",
            "--device",
            str(lab["device"].root),
            "--bundle",
            str(lab["root"] / "missing"),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert json.loads(result.stderr)["status"] == "error"
    assert "Traceback" not in result.stderr


def test_corrupt_journal_is_structured_error(lab):
    device = lab["device"]
    device.install(lab["build"]())
    (device.root / "journal.json").write_text('{"previous": {}}\n')
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "edge_release_lab.cli",
            "recover",
            "--device",
            str(device.root),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "Traceback" not in result.stderr + result.stdout
    payload = json.loads(result.stderr)
    assert payload["status"] == "error"
    assert "journal" in payload["error"]
    assert device.status()["committed"]["sequence"] == 1


def test_cli_rollback_is_nonzero(lab):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "edge_release_lab.cli",
            "install",
            "--device",
            str(lab["device"].root),
            "--bundle",
            str(lab["build"](health=UNHEALTHY)),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert json.loads(result.stdout)["status"] == "rolled_back"
