#!/usr/bin/env python3
"One switch that holds every automatic drafter until the owner says go."

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]

HELD_JOB_TYPES: tuple[str, ...] = (
    "client-care-letter",
    "client-care-letter-finalise",
    "onboarding-loa",
    "sos-to-court-draft",
)

AUTOMATIC_CREATORS: tuple[str, ...] = (
    "ccl-todo-queue",
    "onboarding-todo-queue",
    "mail-intake-classifier",
)


def hold_path() -> Path:
    override = os.environ.get("CASEFORGE_AUTO_DRAFT_HOLD_PATH", "").strip()
    return Path(override) if override else REPO_ROOT / "telemetry" / "auto-draft-hold.json"


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def is_held() -> tuple[bool, str]:
    "(held, reason). Fails closed on an unreadable state file."
    path = hold_path()
    if not path.exists():
        return False, ""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return True, "hold file unreadable"
    if not isinstance(state, dict):
        return True, "hold file unreadable"
    if not state.get("held"):
        return False, ""
    return True, str(state.get("reason") or "held")


def set_hold(*, reason: str, set_by: str = "owner") -> dict[str, Any]:
    state = {"held": True, "reason": reason, "set_by": set_by, "set_utc": _now()}
    path = hold_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    from atomic_json import atomic_write_json
    atomic_write_json(path, state, sort_keys=True)
    return state


def release(*, set_by: str = "owner") -> dict[str, Any]:
    state = {"held": False, "released_by": set_by, "released_utc": _now()}
    path = hold_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    from atomic_json import atomic_write_json
    atomic_write_json(path, state, sort_keys=True)
    return state


def queue_exclusion_sql() -> str:
    "A WHERE fragment for ``agent_jobs`` that skips held automatic drafts."
    held, _reason = is_held()
    if not held:
        return ""
    types = ", ".join(f"'{t}'" for t in HELD_JOB_TYPES)
    creators = ", ".join(f"'{c}'" for c in AUTOMATIC_CREATORS)
    return f" AND NOT (job_type IN ({types}) AND COALESCE(created_user, '') IN ({creators}))"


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
