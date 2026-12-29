#!/usr/bin/env python3
"The owner's on/off switch for the ``ccl`` step (the client care letter maker). Default OFF."
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

REPO_ROOT = TOOLS_DIR.parent

from atomic_json import atomic_write_json
ENV_VAR = "CCL_SWITCH_PATH"
OFF_SUMMARY = "automatic client care letters are switched off until the firm says to start. Press Make now to make one."


def state_path() -> Path:
    override = os.environ.get(ENV_VAR, "").strip()
    return Path(override) if override else REPO_ROOT / "telemetry" / "ccl-switch.json"


def is_on() -> bool:
    try:
        state = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(state, dict) and state.get("on") is True


def _write(on: bool, by: str) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {"on": on, "by": by, "at": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")}
    atomic_write_json(path, state)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("action", choices=("status", "on", "off"))
    parser.add_argument("--by", default="", help="who switched it (recorded in the file)")
    args = parser.parse_args(argv)
    if args.action != "status":
        _write(args.action == "on", args.by)
    print(f"client care letter maker: {'ON' if is_on() else 'OFF'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
