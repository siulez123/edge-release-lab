"""Harmless stand-in for an edge telemetry application; no hardware access."""

import json
import time
from pathlib import Path

config = json.loads(Path(__file__).with_name("config.json").read_text())
while True:
    print(json.dumps({"service": "edge-demo", "status": "ready", "sample": 23.5}), flush=True)
    time.sleep(config["sample_interval_seconds"])
