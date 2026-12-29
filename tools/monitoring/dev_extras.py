#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import box_stats
import worker_schedules

CONTAINER = "caseforge-healthchecks"
MARKER = "HCJSON"
SHELL_CODE = (
    "from hc.api.models import Check\n"
    "import json\n"
    "def kind(c):\n"
    "    try:\n"
    "        return c.ping_set.order_by('-id').values_list('kind', flat=True).first() or ''\n"
    "    except Exception:\n"
    "        return ''\n"
    f"print('{MARKER}' + json.dumps([{{'name': c.name, 'status': c.get_status(), 'last_kind': kind(c), "
    "'last_ping': c.last_ping.isoformat() if c.last_ping else '', 'period': int(c.timeout.total_seconds())}} "
    "for c in Check.objects.all()]))"
)
STATUSES = ("up", "down", "paused", "new", "grace")
PING_KINDS = ("", "start", "fail", "log", "ign")


def parse_checks(text: str) -> list[dict]:
    for line in text.splitlines():
        if line.startswith(MARKER):
            rows = json.loads(line[len(MARKER):])
            return [
                {
                    "name": str(r.get("name") or "")[:80],
                    "status": r.get("status") if r.get("status") in STATUSES else "new",
                    "last_ping": str(r.get("last_ping") or "")[:40],
                    "last_kind": r.get("last_kind") if r.get("last_kind") in PING_KINDS else "",
                    "period_seconds": r.get("period") if isinstance(r.get("period"), int) else None,
                }
                for r in rows
                if isinstance(r, dict)
            ]
    raise ValueError("no check list in the shell output")


def read_checks(runner: Callable[[list[str]], str] | None = None) -> list[dict]:
    argv = ["docker", "exec", CONTAINER, "python", "/opt/healthchecks/manage.py", "shell", "-c", SHELL_CODE]
    out = runner(argv) if runner else subprocess.run(argv, capture_output=True, text=True, timeout=60, check=True).stdout
    return parse_checks(out)


def collect(now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        checks, note = read_checks(), ""
    except Exception as exc:
        checks, note = [], f"Could not check ({type(exc).__name__})"
    try:
        rows = worker_schedules.collect(user=True, now=now)
    except Exception:
        rows = []
    return {
        "box": "dev",
        "generated_at": now.isoformat(timespec="seconds"),
        "schedules": rows,
        "healthchecks": {"available": not note, "note": note, "checks": checks},
    }


def main() -> int:
    token = os.getenv("CASEFORGE_BOX_STATS_TOKEN", "").strip()
    base = os.getenv("CASEFORGE_BOX_STATS_URL", "").strip()
    if not token or not base:
        print("dev_extras: CASEFORGE_BOX_STATS_URL and CASEFORGE_BOX_STATS_TOKEN must be set", file=sys.stderr)
        return 2
    try:
        code = box_stats.push(collect(), base_url=base, token=token, route="/monitor/box-extras")
    except Exception as exc:
        print(f"dev_extras push failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0 if 200 <= code < 300 else 1


if __name__ == "__main__":
    raise SystemExit(main())
