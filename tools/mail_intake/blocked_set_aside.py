#!/usr/bin/env python3
"Close blocked mail-intake jobs whose email no longer exists, so the blocked pile holds only mail a person can act on."

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterable

REPO_ROOT = Path(__file__).resolve().parents[2]
for _path in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from tools.agents import job_queue
from tools.mail_intake import blocked_triage

JOB_TYPE = "mail-intake"
EVENT = "set_aside_message_gone"
MESSAGE = "Set aside: the email is no longer in the mailbox, so there is nothing to file or decide. Nothing was deleted."


def gone_job_ids(rows: Iterable[dict[str, Any]]) -> list[str]:
    "The job ids of triage rows that say the email no longer exists. ``moved`` is not ``gone``."
    return [
        str(row["job_id"])
        for row in rows
        if row.get("outcome") == blocked_triage.GONE_OR_MOVED and row.get("sub") == "gone" and row.get("job_id")
    ]


def read_triage(path: Path) -> list[dict[str, Any]]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def set_aside(
    job_ids: Iterable[str], *, mailbox_fn: Callable[[dict[str, Any]], str] | None, apply: bool = False, db_path: str | Path | None = None
) -> dict[str, Any]:
    "Close each still-blocked mail-intake job whose message the mailbox says is gone now. Counts only."
    counts: Counter[str] = Counter()
    for job_id in dict.fromkeys(job_ids):
        job = job_queue.get_job(job_id, db_path=db_path)
        if not job or job.get("job_type") != JOB_TYPE:
            counts["not_a_mail_job"] += 1
            continue
        if job.get("status") != "blocked":
            counts["no_longer_blocked"] += 1
            continue
        if not apply:
            counts["would_set_aside"] += 1
            continue
        try:
            where = str(mailbox_fn(job) if mailbox_fn else "unknown")
        except Exception:
            where = "unknown"
        if where != "gone":
            counts[f"kept_message_is_{where}"] += 1
            continue
        job_queue.update_job(
            job_id, status="cancelled", event_type=EVENT, event_message=MESSAGE,
            event_payload={"by": "blocked_set_aside", "blocker_text": str(job.get("blocker_text") or "")[:200]}, db_path=db_path,
        )
        counts["set_aside"] += 1
    return {"apply": apply, **dict(sorted(counts.items()))}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--triage", required=True, type=Path, help="The --out file of a blocked_triage run.")
    parser.add_argument("--db-path", default="", help="Override the ops database path.")
    parser.add_argument("--apply", action="store_true", help="Close the jobs. Without it, counts only.")
    args = parser.parse_args(argv)
    ids = gone_job_ids(read_triage(args.triage))
    probe = None
    if args.apply:
        _replay_fn, probe = blocked_triage._live_wiring(argparse.Namespace(db_path=args.db_path))
    result = set_aside(ids, mailbox_fn=probe, apply=args.apply, db_path=args.db_path or None)
    print(json.dumps({"triage_rows_saying_gone": len(ids), **result}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
