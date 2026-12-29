#!/usr/bin/env python3

from __future__ import annotations

import json
import os
import re
import socket
import sys
import time
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

_UNIT_RE = re.compile(r"^[A-Za-z0-9:_.\\@-]{1,120}$")


def message_for(unit: str, host: str) -> str:
    name = unit if _UNIT_RE.match(unit) else "a unit"
    return f"CaseForge: {name} failed on {host}. Look at its journal."


WINDOW_SECONDS = 6 * 3600


def _state_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "caseforge-alert" / "unit_failure_state.json"


def plan(unit: str, state: dict, now: float) -> tuple[str, dict, int]:
    entry = dict(state.get(unit) or {})
    last = float(entry.get("last_sent") or 0)
    held = int(entry.get("held") or 0)
    new = dict(state)
    if last and now - last < WINDOW_SECONDS:
        new[unit] = {"last_sent": last, "held": held + 1}
        return "hold", new, 0
    new[unit] = {"last_sent": now, "held": 0}
    return "send", new, held


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    unit = args[0] if args else ""
    from monitoring import telegram_secretary_alert

    path = _state_path()
    key = unit if _UNIT_RE.match(unit) else "a unit"
    action, new_state, since = plan(key, _load(path), time.time())
    if action == "hold":
        _save(path, new_state)
        return 0
    text = message_for(unit, socket.gethostname())
    if since:
        text += f" It failed {since} more time{'s' if since != 1 else ''} since the last message."
    result = telegram_secretary_alert.send_ops_alert(text)
    if result.get("sent"):
        _save(path, new_state)
    if not result.get("sent"):
        print(f"unit_failure_alert: not sent ({result.get('reason')})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
