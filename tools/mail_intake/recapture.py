#!/usr/bin/env python3
"Write a waiting mail job's raw capture again when its capture file has been removed."

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
for _path in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from tools.agents import job_queue
from tools.mail_intake import raw_capture

JOB_TYPE = "mail-intake"

Fetch = Callable[[str], tuple[dict[str, Any], list[dict[str, Any]], bytes | None]]


def missing_captures(db_path: str | Path | None = None) -> list[dict[str, str]]:
    "Blocked mail-intake jobs whose state names a capture file that is not on disk: ``{job_id, message_id}`` each."
    out = []
    with job_queue.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT job_id, payload_json, state_json FROM agent_jobs WHERE job_type = ? AND status = 'blocked'", (JOB_TYPE,)
        ).fetchall()
    for job_id, payload, state in rows:
        message_id = str((json.loads(payload or "{}") or {}).get("message_id") or "")
        capture = (json.loads(state or "{}") or {}).get("raw_capture") or {}
        eml = str(capture.get("eml_path") or "")
        if message_id and not (eml and Path(eml).is_file()):
            out.append({"job_id": str(job_id), "message_id": message_id})
    return out


def recapture(jobs: list[dict[str, str]], *, fetch: Fetch | None, apply: bool = False, capture_root: Path | None = None) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    for job in jobs:
        if not apply:
            counts["would_fetch"] += 1
            continue
        try:
            message, attachments, mime = fetch(job["message_id"])
        except Exception as exc:
            counts["gone" if int(getattr(exc, "status", 0) or 0) == 404 else "fetch_failed"] += 1
            continue
        result = raw_capture.capture_message_raw(message, attachments, mime_bytes=mime, capture_root=capture_root)
        counts["captured" if result.get("captured") else "capture_failed"] += 1
    return {"apply": apply, "missing": len(jobs), **dict(sorted(counts.items()))}


def _live_fetch() -> Fetch:
    from documents.print_email_to_pdf import fetch_message_mime
    from tools.agents.email_print_archive import fetch_file_attachments
    from tools.mail_intake import classifier, replay
    from tools.mail_intake.core import make_mail_client

    base = replay.build_parser().parse_args([])
    client = make_mail_client(replay._classifier_args(base, "", False))

    def fetch(message_id: str):
        message = classifier.fetch_message(client, message_id)
        try:
            attachments = fetch_file_attachments(client, message_id)
        except Exception:
            attachments = []
        try:
            mime = fetch_message_mime(client.mailbox_upn, message_id, client.token())
        except Exception:
            mime = None
        return message, attachments, mime

    return fetch


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db-path", default="", help="Override the ops database path.")
    parser.add_argument("--limit", type=int, default=0, help="At most N jobs (0 = all).")
    parser.add_argument("--jobs", type=Path, help="Only the job ids listed in this file, one a line (the Review page's queue, say).")
    parser.add_argument("--apply", action="store_true", help="Fetch and write. Without it, a count only.")
    args = parser.parse_args(argv)
    jobs = missing_captures(args.db_path or None)
    if args.jobs:
        wanted = {line.strip() for line in args.jobs.read_text(encoding="utf-8").splitlines() if line.strip()}
        jobs = [job for job in jobs if job["job_id"] in wanted]
    if args.limit > 0:
        jobs = jobs[: args.limit]
    print(json.dumps(recapture(jobs, fetch=_live_fetch() if args.apply else None, apply=args.apply), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
