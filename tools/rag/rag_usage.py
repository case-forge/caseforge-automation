"rag_usage.py - count every RAG query and report on the counts."

from __future__ import annotations

import argparse
import datetime
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

_TOOLS_DIR = Path(__file__).resolve().parent.parent
EVENT_NAME = "rag_query"
_RAG_MODULE_PREFIXES = ("rag.", "tools.rag.", "rag_indexer", "matter_content_indexer", "rag_usage")


def _caller_module(start_depth: int = 2) -> str:
    "Name of the first calling module outside the rag indexers themselves."
    try:
        frame = sys._getframe(start_depth)
        while frame is not None:
            name = str(frame.f_globals.get("__name__", ""))
            if name == "__main__":
                return "cli"
            if name and not name.startswith(_RAG_MODULE_PREFIXES):
                return name[:80]
            frame = frame.f_back
    except Exception:
        pass
    return "unknown"


def record_query(collection: str, hits: int, *, scoped: bool, elapsed_s: float) -> None:
    "Record one rag_query event. Never raises."
    try:
        caller = _caller_module()
        if str(_TOOLS_DIR) not in sys.path:
            sys.path.insert(0, str(_TOOLS_DIR))
        from telemetry_sqlite import record_runtime_event

        record_runtime_event(
            {
                "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "event_name": EVENT_NAME,
                "runtime_label": "rag",
                "model_label": "",
                "command": "rag query",
                "files_read": [],
                "files_written": [],
                "sections_skipped": [],
                "metrics": {
                    "collection": str(collection),
                    "hits": int(hits),
                    "matter_scoped": bool(scoped),
                    "elapsed_s": round(float(elapsed_s), 3),
                    "caller": caller,
                },
            }
        )
    except Exception:
        pass


def _open_readonly() -> sqlite3.Connection:
    if str(_TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(_TOOLS_DIR))
    import telemetry_sqlite

    path = telemetry_sqlite.resolve_db_path()
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def build_report(days: int, conn: Optional[sqlite3.Connection] = None, now: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    now = now or datetime.datetime.now(datetime.timezone.utc)
    since = (now - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    own = conn is None
    conn = conn or _open_readonly()
    try:
        rows = conn.execute(
            "SELECT timestamp, metrics_json FROM runtime_activation_events "
            "WHERE event_name = ? AND timestamp >= ? ORDER BY timestamp",
            (EVENT_NAME, since),
        ).fetchall()
    finally:
        if own:
            conn.close()
    per_day: Counter = Counter()
    per_caller: Counter = Counter()
    zero = 0
    for ts, mj in rows:
        try:
            m = json.loads(mj or "{}")
        except ValueError:
            m = {}
        per_day[str(ts)[:10]] += 1
        per_caller[str(m.get("caller", "unknown"))] += 1
        if int(m.get("hits", 0) or 0) == 0:
            zero += 1
    total = len(rows)
    return {
        "days": days,
        "total": total,
        "per_day": dict(sorted(per_day.items())),
        "per_caller": dict(per_caller.most_common()),
        "zero_hit_share": round(zero / total, 3) if total else None,
        "first_query": rows[0][0] if rows else None,
        "last_query": rows[-1][0] if rows else None,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        report = build_report(args.days)
    except Exception as exc:
        print(f"rag_usage: cannot read telemetry: {type(exc).__name__}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    print(f"RAG queries, last {report['days']} days: {report['total']}")
    if report["total"]:
        share = report["zero_hit_share"] * 100
        print(f"Zero-hit share: {share:.1f}%")
        print(f"First: {report['first_query']}  Last: {report['last_query']}")
        print("Per day:")
        for d, n in report["per_day"].items():
            print(f"  {d}  {n}")
        print("Per caller:")
        for c, n in report["per_caller"].items():
            print(f"  {c}  {n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
