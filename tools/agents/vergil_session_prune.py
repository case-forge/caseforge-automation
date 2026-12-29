#!/usr/bin/env python3
"Scheduled trigger for vergil.sessions' prune/cleanup functions."

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from vergil import sessions as core_sessions
from vergil.user_state import SESSION_DIR, archive_dir

DEFAULT_TTL_DAYS = 30


def _telemetry_root() -> Path:
    root = os.environ.get("CASEFORGE_TELEMETRY_ROOT", "").strip()
    return Path(root) if root else TOOLS_DIR.parent / "telemetry"


def _prune_guard_blocks(days: int, *, now: float | None = None) -> int:
    "Drop guard-block rows older than ``days`` (rows with no readable time too), by an atomic replace."
    target = _telemetry_root() / "goose-guard-blocks.jsonl"
    if not target.exists():
        return 0
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime((now if now is not None else time.time()) - days * 86400))

    def _ts(line: str) -> str:
        try:
            return str(json.loads(line).get("ts") or "")
        except (ValueError, AttributeError):
            return ""

    lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if _ts(line) >= cutoff]
    if len(kept) == len(lines):
        return 0
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text("".join(kept), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    return len(lines) - len(kept)


def _prune_conversations(days: int, *, now: float | None = None) -> int:
    "Remove conversations with no turn in the last ``days`` days, and orphan turns older than that."
    override = os.environ.get("VERGIL_CONVERSATION_DB", "").strip()
    path = Path(override) if override else _telemetry_root() / "vergil-conversations.sqlite3"
    if not path.exists():
        return 0
    cutoff = (time.time() if now is None else now) - days * 86400
    stale = (
        "SELECT c.session_id FROM conversations c WHERE c.created_utc < ? AND NOT EXISTS "
        "(SELECT 1 FROM turns t WHERE t.session_id = c.session_id AND t.created_utc >= ?)"
    )
    conn = sqlite3.connect(str(path), timeout=5)
    try:
        removed = conn.execute(f"DELETE FROM turns WHERE session_id IN ({stale})", (cutoff, cutoff)).rowcount
        conn.execute(f"DELETE FROM conversations WHERE session_id IN ({stale})", (cutoff, cutoff))
        removed += conn.execute(
            "DELETE FROM turns WHERE created_utc < ? AND session_id NOT IN (SELECT session_id FROM conversations)", (cutoff,)
        ).rowcount
        conn.commit()
    finally:
        conn.close()
    return int(removed)


def _known_accounts() -> list[str]:
    if not SESSION_DIR.exists():
        return []
    accounts = []
    for child in sorted(SESSION_DIR.iterdir()):
        if child.is_dir() and child.name.endswith("-sessions"):
            accounts.append(child.name[: -len("-sessions")])
    return accounts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ttl-days", type=int, default=DEFAULT_TTL_DAYS)
    ap.add_argument("--dry-run", action="store_true", help="report counts only, delete nothing")
    args = ap.parse_args()

    accounts = _known_accounts()
    result: dict[str, object] = {"ttl_days": args.ttl_days, "accounts": {}}

    for username in accounts:
        user_archive_dir = archive_dir(username)
        expired = core_sessions.expired_session_files(user_archive_dir, args.ttl_days)
        pruned = 0 if args.dry_run else core_sessions.prune_expired_sessions(user_archive_dir, args.ttl_days)
        result["accounts"][username] = {"expired_found": len(expired), "pruned": pruned}

    if not args.dry_run:
        try:
            result["guard_blocks_pruned"] = _prune_guard_blocks(args.ttl_days)
        except OSError as exc:
            result["guard_blocks_prune_error"] = type(exc).__name__
        try:
            result["conversation_turns_pruned"] = _prune_conversations(args.ttl_days)
        except (OSError, sqlite3.Error) as exc:
            result["conversation_prune_error"] = type(exc).__name__

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
