#!/usr/bin/env python3
"One switch that holds the automatic filing of emails into client folders."

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]

REASON = "email_filing_on_hold"
DEFAULT_REASON = "held by default until released"
AUTOMATIC_CREATORS: tuple[str, ...] = ("mail-intake-classifier", "graph-webhook")
CASEFLOW_FILING_STEPS: tuple[str, ...] = ("court_reply", "sos_received")
HELD_SUMMARY = "Held: the automatic filing of emails is paused. A person can still run this step."


def hold_path() -> Path:
    override = os.environ.get("CASEFORGE_EMAIL_FILING_HOLD_PATH", "").strip()
    return Path(override) if override else REPO_ROOT / "telemetry" / "email-filing-hold.json"


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def is_held() -> tuple[bool, str]:
    "(held, reason). Held unless the state file is readable and says ``\"held\": false``."
    path = hold_path()
    if not path.exists():
        return True, DEFAULT_REASON
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return True, "hold file unreadable"
    if not isinstance(state, dict) or state.get("held") is not False:
        return True, str((state.get("reason") if isinstance(state, dict) else "") or "held")
    return False, ""


def holds_job(job: dict[str, Any]) -> bool:
    "Is this print job one the hold stops from filing? An automatic creator's job, while held. A dry"
    if bool((job.get("payload") or {}).get("dry_run")):
        return False
    return str(job.get("created_user") or "") in AUTOMATIC_CREATORS and is_held()[0]


def _write(state: dict[str, Any]) -> dict[str, Any]:
    path = hold_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    from atomic_json import atomic_write_json
    atomic_write_json(path, state, sort_keys=True)
    return state


def set_hold(*, reason: str, set_by: str = "owner") -> dict[str, Any]:
    return _write({"held": True, "reason": reason, "set_by": set_by, "set_utc": _now()})


def release(*, set_by: str = "owner") -> dict[str, Any]:
    return _write({"held": False, "released_by": set_by, "released_utc": _now()})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    hold = sub.add_parser("hold")
    hold.add_argument("--reason", required=True)
    sub.add_parser("release")
    args = parser.parse_args(argv)

    if args.command == "hold":
        print(json.dumps(set_hold(reason=args.reason), indent=2))
    elif args.command == "release":
        print(json.dumps(release(), indent=2))
    else:
        held, reason = is_held()
        print(json.dumps({"held": held, "reason": reason, "path": str(hold_path())}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
