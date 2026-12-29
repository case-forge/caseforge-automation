#!/usr/bin/env python3
"Agree saves the email: file one checked email into its client's folder through the standard archive job."
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
for _path in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from tools.agents import job_queue
from tools.mail_intake import classifier, replay
from tools.onboarding.pipeline import billed

DONE_STATUSES = frozenset({"done", "succeeded", "completed"})
INTERNAL_MAIL_REASONS = frozenset({"internal_firm_mail_no_action"})


def archive_key(message_id: str) -> str:
    "The idempotency key ``classifier._enqueue_downstream`` gives this email's archive job."
    return f"mail-intake-classifier:{classifier.DOWNSTREAM_EMAIL_PRINT_JOB}:{classifier._hash(message_id)}"


def _result(status: str, why: str = "", **extra: Any) -> dict[str, Any]:
    return {"filed": status in {"queued", "already_saved", "already_queued"}, "status": status, "why": why, **extra}


def _existing(message_id: str, db_path: str | None) -> dict[str, Any] | None:
    "The archive job the classifier's own enqueue keys for this email, if one was ever queued (by it or by an Agree)."
    return job_queue.get_job_by_idempotency_key(archive_key(message_id), db_path=db_path)


def agree_save(job_id: str, *, db_path: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    "File the email of mail-intake job ``job_id`` into its client's folder. Never raises."
    try:
        parser = replay.build_parser()
        argv = ["--job-id", job_id, "--model", "stored"]
        if db_path:
            argv += ["--db-path", db_path]
        args = parser.parse_args(argv)
        job = replay.stored_job(job_id=job_id, db_path=args.db_path)
        message_id = str(((job or {}).get("payload") or {}).get("message_id") or "").strip()
        if not message_id:
            return _result("not_filed", "that job carries no email id")
        classification = replay.replay(args)
    except SystemExit as exc:
        return _result("not_filed", f"the email could not be read again ({str(exc)[:120]})")
    except Exception as exc:
        return _result("not_filed", f"the email could not be read again ({type(exc).__name__})")

    route = str(((classification.get("routing") or {}).get("applied_route") or {}).get("route") or "")
    if route not in classifier.FILEABLE_ROUTES:
        return _result("not_filed", f"{route or 'that route'} is not filed to a client folder")
    reco = classification.get("recommendation") if isinstance(classification.get("recommendation"), dict) else {}
    if str(reco.get("processed_reason") or "") in INTERNAL_MAIL_REASONS:
        return _result("not_filed", "staff writing to staff is not filed to a client folder")
    matter = classification.get("matter") if isinstance(classification.get("matter"), dict) else {}
    filing = classification.get("filing") if isinstance(classification.get("filing"), dict) else {}
    matter_folder = str(filing.get("matter_folder") or "").strip()
    target_folder = str(filing.get("target_folder") or "").strip()
    if not matter or not matter.get("matched") or not matter_folder:
        return _result("not_filed", "no client folder matched this email")

    already = _existing(message_id, db_path)
    if already:
        status = str(already.get("status") or "")
        return _result("already_saved" if status in DONE_STATUSES else "already_queued", "", archive_job=str(already.get("job_id") or ""))

    forced = str(reco.get("recommended_job_type") or "") != classifier.DOWNSTREAM_EMAIL_PRINT_JOB
    if forced:
        if not target_folder or str(filing.get("target_folder_status") or "") == "missing":
            return _result("not_filed", "the client's folder has no place for this kind of email")
        classification = {**classification, "recommendation": {**reco, "recommended_job_type": classifier.DOWNSTREAM_EMAIL_PRINT_JOB}}
    if dry_run:
        return _result("would_queue", "dry run: nothing was queued", forced=forced, route=route)

    queued = classifier._enqueue_downstream(
        classification, message_id, message=None, db_path=db_path, dry_run=False,
    )
    if not queued.get("job_id"):
        return _result("not_filed", str(queued.get("reason") or "the archive job was not queued"))
    return _result("queued" if queued.get("enqueued") else "already_queued", "", archive_job=str(queued["job_id"]), forced=forced, route=route)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--job-id", required=True, help="mail-intake queue job id of the email a person agreed with.")
    parser.add_argument("--db-path", default="")
    parser.add_argument("--dry-run", action="store_true", help="Say what would be filed; queue nothing.")
    args = parser.parse_args(argv)
    print(json.dumps(agree_save(args.job_id, db_path=args.db_path or None, dry_run=args.dry_run)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
