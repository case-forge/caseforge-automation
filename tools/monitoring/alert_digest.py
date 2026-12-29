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

PROPOSALS_LABEL = "field audit proposals"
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


def _grouped(rows: list[dict[str, Any]]) -> tuple[list, list]:
    "(digest groups, board-only groups) as ``(label, rows)``, biggest first."
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        route = row.get("route") or ""
        if route not in ("digest", "board"):
            continue
        groups.setdefault((route, row.get("label") or row.get("source") or "other"), []).append(row)
    digest, board = (
        sorted(((label, g) for (route, label), g in groups.items() if route == wanted), key=lambda kv: (-len(kv[1]), kv[0]))
        for wanted in ("digest", "board")
    )
    return digest, board


def _sentence(text: str) -> str:
    "A held message as a list entry: no tag, no system name, and no matter number (the client column names who)."
    said = re.sub(r"^\s*\[[^\]]*\]\s*", "", text)
    said = re.sub(r"^(Case flow|Documenso|CaseForge):\s*", "", said)
    said = re.sub(r"\s*(?:\bfor|--)\s+matter \d+\b", "", said)
    said = re.sub(r"\bmatter \d+\b\s*", "", said).strip()
    return said[:1].upper() + said[1:]


def _entries(label: str, group: list[dict[str, Any]]) -> list[tuple[str, int | None, str]]:
    "``(key, matter_id, title)``: one for each client a group is about, else one for each unit or message. The latest wins."
    found: dict[str, tuple[int | None, str]] = {}
    for row in group:
        text = str(row.get("text", ""))
        matters = [int(m) for m in _MATTER.findall(text)]
        for matter in matters:
            found[f"matter {matter}"] = (matter, _sentence(text))
        if not matters:
            for key in _UNIT.findall(text) or [_sentence(text)[:80] or label]:
                found[key] = (None, _sentence(text) or label)
    return [(key, matter, title) for key, (matter, title) in found.items()]


def _proposal_entries() -> list[tuple[str, int | None, str]]:
    "One entry for each open field audit proposal, which the held message only counts."
    from onboarding import field_audit

    return [
        (str(n["notice_id"]), int(n["matter_id"]) if str(n.get("matter_id") or "").isdigit() else None, str(n.get("title") or ""))
        for n in field_audit.proposals()
    ]


def add_todos(rows: list[dict[str, Any]], today: str) -> int:
    "Put what the digest is about on the to-do list, one entry per client, none while the same one is still open."
    from todos import todo_store

    digest, _board = _grouped(rows)
    added = 0
    for label, group in digest:
        proposals = label == PROPOSALS_LABEL
        entries = _proposal_entries() if proposals else _entries(label, group)
        names = todo_store.client_names(sorted({m for _k, m, _t in entries if m is not None}))
        for key, matter, title in entries:
            prefix = f"{label}|{key}|"
            ref = prefix if proposals else f"{prefix}{today}"
            if todo_store.has_entry(todo_store.DIGEST_SOURCE, prefix, open_only=not proposals):
                continue
            if matter is not None and matter not in names:
                title = f"Matter {matter}: {title}"
            todo_store.create(title, matter_id=matter, source=todo_store.DIGEST_SOURCE, source_ref=ref, created_by="Morning digest")
            added += 1
    return added


def build(rows: list[dict[str, Any]], since: str) -> str:
    "The digest text for held rows, or \"\" when there is nothing to say."
    digest, board = _grouped(rows)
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
    try:
        add_todos(rows, now.date().isoformat())
    except Exception as exc:
        print(f"alert_digest: to-do list not written ({type(exc).__name__})", file=sys.stderr)
    from monitoring import telegram_secretary_alert

    result = telegram_secretary_alert.send_ops_alert(text, route="page", kind="digest")
    if result.get("sent"):
        return 0
    print(f"alert_digest: not sent ({result.get('reason')})", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
