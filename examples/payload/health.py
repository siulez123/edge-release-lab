"""Readiness contract: a nonzero exit prevents the release from committing."""

import json
from pathlib import Path

config = json.loads(Path("config.json").read_text())
assert config["sample_interval_seconds"] > 0
assert Path("app.py").is_file()
print("ready")
