#!/usr/bin/env python3
from __future__ import annotations

import datetime
import json
import os
import sys
from pathlib import Path

TELEMETRY_DIR = Path(__file__).resolve().parents[2] / "telemetry"

_TOOLS_DIR = str(Path(__file__).resolve().parents[1])
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from atomic_json import atomic_write_json


def main(argv: list[str]) -> int:
    if len(argv) != 2 or "/" in argv[1]:
        print("usage: record_unit_result.py <file name under telemetry/>", file=sys.stderr)
        return 2
    payload = {
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "result": os.environ.get("SERVICE_RESULT", ""),
        "exit_status": os.environ.get("EXIT_STATUS", ""),
    }
    dest = TELEMETRY_DIR / argv[1]
    atomic_write_json(dest, payload, indent=None)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
