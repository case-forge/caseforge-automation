#!/usr/bin/env python3
"The one morning Telegram message: what was held off the phone since the last digest."

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path
from typing import Any

_TOOLS_DIR = str(Path(__file__).resolve().parents[1])
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

import monitoring.telegram_log as telegram_log

MAX_LOOKBACK = dt.timedelta(hours=72)
_MATTER = re.compile(r"\bmatter (\d+)\b")
_UNIT = re.compile(r"\b([\w@.-]+\.(?:service|timer))\b")
_SHOWN = 6


def window_start(now: dt.datetime, last_digest: str) -> str:
    "ISO UTC time the digest covers from: the last digest, but never further back than ``MAX_LOOKBACK``."
    floor = (now - MAX_LOOKBACK).isoformat(timespec="seconds").replace("+00:00", "Z")
    return max(last_digest, floor) if last_digest else floor


def _names(rows: list[dict[str, Any]]) -> str:
    "The matter numbers, else the unit names, behind a group: most frequent first, a few shown, the rest counted."
    counts: dict[str, int] = {}
    for row in rows:
        text = str(row.get("text", ""))
        found = [f"matter {m}" for m in _MATTER.findall(text)] or _UNIT.findall(text)
        for name in dict.fromkeys(found):
            counts[name] = counts.get(name, 0) + 1
    if not counts:
        return ""
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    shown = [f"{name} x{n}" if n > 1 else name for name, n in ordered[:_SHOWN]]
    more = len(ordered) - _SHOWN
    return ": " + ", ".join(shown) + (f" (+{more} more)" if more > 0 else "")


def build(rows: list[dict[str, Any]], since: str) -> str:
    "The digest text for held rows, or \"\" when there is nothing to say."
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        route = row.get("route") or ""
        if route not in ("digest", "board"):
            continue
        groups.setdefault((route, row.get("label") or row.get("source") or "other"), []).append(row)
    digest = sorted(((label, g) for (route, label), g in groups.items() if route == "digest"), key=lambda kv: (-len(kv[1]), kv[0]))
    board = sorted(((label, g) for (route, label), g in groups.items() if route == "board"), key=lambda kv: (-len(kv[1]), kv[0]))
    if not digest and not board:
        return ""
    lines = [f"Morning digest, since {since[:16].replace('T', ' ')} UTC"]
    lines += [f"{len(g)} {label}{_names(g)}" for label, g in digest]
    if board:
        lines.append("Logged only, not sent: " + ", ".join(f"{len(g)} {label}" for label, g in board))
    lines.append("Detail: System health in the CRM menu.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print the message, send nothing")
    args = parser.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)
    last = telegram_log.last_digest_utc()
    since = window_start(now, last)
    rows = [r for r in telegram_log.held(since) if not last or r.get("sent_utc", "") > last]
    text = build(rows, since)
    if not text:
        print("alert_digest: nothing held; nothing sent")
        return 0
    if args.dry_run:
        print(text)
        return 0
    from monitoring import telegram_secretary_alert

    result = telegram_secretary_alert.send_ops_alert(text, route="page", kind="digest")
    if result.get("sent"):
        return 0
    print(f"alert_digest: not sent ({result.get('reason')})", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
