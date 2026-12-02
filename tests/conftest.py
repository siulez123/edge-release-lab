from pathlib import Path

import pytest

from edge_release_lab.bundle import build_bundle, generate_keys
from edge_release_lab.demo import APP, HEALTHY
from edge_release_lab.device import Device


@pytest.fixture
def lab(tmp_path):
    keys = tmp_path / "keys"
    generate_keys(keys)
    source = tmp_path / "source"
    source.mkdir()
    (source / "health.py").write_bytes(HEALTHY)
    (source / "app.py").write_bytes(APP)
    profile = {
        "device_id": "test-01",
        "arch": "aarch64",
        "os": "linux",
        "l4t": "36.4.0",
        "simulated": True,
    }
    device = Device(tmp_path / "device")
    device.provision(profile, keys / "release.pub")

    def build(sequence=1, version=None, health=HEALTHY, **kwargs) -> Path:
        (source / "health.py").write_bytes(health)
        output = tmp_path / f"release-{sequence}.bundle"
        build_bundle(
            source, output, keys / "signing.key", version or f"1.0.{sequence}", sequence, **kwargs
        )
        return output

    return {
        "keys": keys,
        "source": source,
        "profile": profile,
        "device": device,
        "build": build,
        "root": tmp_path,
    }
