"A blocked queue job that a person must act on becomes a notice with a ``JOB-`` code, a plain cause and a fix."
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Mapping

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

NOTICE_KIND = "job_blocked"
COMPLETED_JOB_TYPE = "documenso-document-completed"
FILING_JOB_TYPE = "email-print-archive"
_FILING_NOT_LOST_RE = re.compile(r"HTTP 404 for (?:GET|PATCH) \S*/messages|HTTP 412 for PATCH \S*/messages")
TITLE_MAX = 80

CODES: dict[str, tuple[str, str, str, str]] = {
    "JOB-SIGN-01": (
        "signing",
        "A signed document has no client attached",
        "A document was signed in Documenso but it carries no matter number and could not be matched to a client by its signer, so it has not been filed.",
        "Open it in Documenso, find whose it is and save it in that client's folder by hand. Dismiss this notice when it is filed.",
    ),
    "JOB-SIGN-02": (
        "signing",
        "A signed document names a matter we cannot find",
        "A signed document carries a matter number that matches no client folder, so it has not been filed.",
        "Check the matter number on the envelope against the client record, then file the document by hand. Dismiss this notice when it is filed.",
    ),
    "JOB-SIGN-03": (
        "signing",
        "A signed document's client folder is missing",
        "A signed document was matched to a client but that client's folder cannot be found or reached, so it has not been filed.",
        "Check the client's folder has not moved or been renamed, then file the document by hand. Dismiss this notice when it is filed.",
    ),
    "JOB-SIGN-04": (
        "signing",
        "A signed document could not be fetched or saved",
        "The signed PDF could not be downloaded from Documenso or saved to the client's folder, after retrying.",
        "Open the document in Documenso, download it and file it by hand. Tell the owner if it keeps happening. Dismiss this notice when it is filed.",
    ),
    "JOB-SIGN-05": (
        "signing",
        "A new client's form came back with no client record to use",
        "A New Client Form came back signed but the waiting entry it belongs to is missing or was cancelled, so nothing was made from it.",
        "Check the New client list for the client. If they are wanted, press the new client button again; the signed form is still in Documenso.",
    ),
    "JOB-SIGN-09": (
        "signing",
        "A signed document stopped for a reason not listed",
        "The filing job for a signed document stopped with a reason this table does not know, so it has not been filed.",
        "Open the document in Documenso and file it by hand, and tell the owner the code so the reason can be added.",
    ),
    "JOB-MAIL-01": (
        "filing email",
        "An email was not saved to its client's folder",
        "The job that prints an email and saves it to the client's folder failed and will not try again, so the email is in Outlook only.",
        "Find the email in Outlook and save it to the client's folder by hand. Dismiss this notice when it is filed.",
    ),
}
RETIRED: dict[str, str] = {}

_COMPLETION_REASONS: dict[str, str] = {
    "missing_external_id": "JOB-SIGN-01",
    "template_external_id": "JOB-SIGN-01",
    "matter_not_found": "JOB-SIGN-02",
    "matter_folder_missing": "JOB-SIGN-03",
    "fetch_or_file_failed": "JOB-SIGN-04",
    "pending_new_client_not_found": "JOB-SIGN-05",
    "pending_new_client_cancelled": "JOB-SIGN-05",
    "pending_new_client_not_made": "JOB-SIGN-05",
}
SILENT_REASONS = frozenset({"pending_new_client_being_created"})


def describe(code: str) -> dict[str, str]:
    "``{\"code\", \"area\", \"headline\", \"cause\", \"fix\"}`` for a registered code; empty for one that is not (never guesses)."
    row = CODES.get(code)
    return {"code": code, "area": row[0], "headline": row[1], "cause": row[2], "fix": row[3]} if row else {}


def classify(job_type: str, reason: str) -> str:
    "The code for a blocked job, or \"\" when no person needs to act (a silent reason, or a job type this does not cover)."
    if job_type != COMPLETED_JOB_TYPE:
        return ""
    reason = str(reason or "").strip()
    if reason in SILENT_REASONS:
        return ""
    return _COMPLETION_REASONS.get(reason, "JOB-SIGN-09")


def classify_failed(job_type: str, error: str) -> str:
    "The code for a job that failed for good, or \"\": an email that was never saved to its client's folder (issue: ten were"
    if job_type != FILING_JOB_TYPE or _FILING_NOT_LOST_RE.search(str(error or "")):
        return ""
    return "JOB-MAIL-01"


def _dedupe(job_id: str) -> str:
    return f"{NOTICE_KIND}:{job_id}"


def _title(info: Mapping[str, str], code: str) -> str:
    return f"{info['headline']} ({code})"


def raise_block(job: Mapping[str, Any], code: str, *, document_title: str = "", db_path: str | Path | None = None) -> bool:
    "Open the notice for a blocked job. True when it is new, False when one is already open for this job (one block is"
    import robot_notices

    info = describe(code)
    if not info:
        return False
    payload = job.get("payload") if isinstance(job.get("payload"), Mapping) else {}
    document_id = str(payload.get("document_id") or "").strip()
    which = f"Documenso document {document_id}" if document_id else "A Documenso document"
    named = f"{which}: {document_title.strip()[:TITLE_MAX]}." if document_title.strip() else f"{which}."
    target = payload.get("explicit_target") if isinstance(payload.get("explicit_target"), Mapping) else {}
    if str(job.get("job_type") or "") == FILING_JOB_TYPE:
        kind = str(target.get("file_category") or "").strip()
        named = f"{kind + ' email' if kind else 'An email'} of about {str(job.get('created_utc') or '')[:10]}."
    key = _dedupe(str(job.get("job_id") or ""))
    if any(n["dedupe_key"] == key for n in robot_notices.list_open(limit=500, db_path=db_path)):
        return False
    robot_notices.add(
        NOTICE_KIND,
        _title(info, code),
        f"{named} {info['cause']} {info['fix']}"[:500],
        matter_id=str(job.get("matter_id") or target.get("matter_id") or ""),
        client_name=str(target.get("client_name") or ""),
        dedupe_key=key,
        db_path=db_path,
    )
    return True


def sync(job: Mapping[str, Any], status: str, *, document_title: str = "", db_path: str | Path | None = None) -> str:
    "Called after a job's status is written. A job now ``blocked`` for a reason a person can act on opens its notice;"
    try:
        import robot_notices

        job_id = str(job.get("job_id") or "")
        if not job_id:
            return ""
        if status == "failed" and (code := classify_failed(str(job.get("job_type") or ""), str(job.get("error_text") or ""))):
            raise_block(job, code, db_path=db_path)
            return code
        if status != "blocked":
            robot_notices.resolve(_dedupe(job_id), db_path=db_path)
            return ""
        code = classify(str(job.get("job_type") or ""), str(job.get("blocker_text") or ""))
        if code:
            raise_block(job, code, document_title=document_title, db_path=db_path)
        return code
    except Exception:
        return ""


def blocked_jobs(since: str = "", *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    "Jobs blocked right now for a reason a person can act on: ``{\"job\", \"code\"}``, oldest first. Read only."
    from agents import job_queue

    out: list[dict[str, Any]] = []
    with job_queue.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT job_id FROM agent_jobs WHERE status = 'blocked' AND job_type = ? AND created_utc >= ? ORDER BY created_utc",
            (COMPLETED_JOB_TYPE, since or ""),
        ).fetchall()
    for row in rows:
        job = job_queue.get_job(row["job_id"], db_path=db_path)
        code = classify(str((job or {}).get("job_type") or ""), str((job or {}).get("blocker_text") or ""))
        if job and code:
            out.append({"job": job, "code": code})
    return out


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("list", "raise"):
        p = sub.add_parser(name)
        p.add_argument("--since", default="", help="only jobs created on or after this date (YYYY-MM-DD); required for raise")
    sub.add_parser("explain").add_argument("code")
    args = parser.parse_args(argv)
    if args.cmd == "explain":
        info = describe(str(args.code).strip().upper())
        print(json.dumps(info or {"error": "not a registered code"}, indent=2))
        return 0 if info else 1
    if args.cmd == "raise" and not args.since:
        print("raise needs --since: it opens a notice for every matching blocked job, so say how far back.", file=sys.stderr)
        return 2
    rows = blocked_jobs(args.since)
    for row in rows:
        job = row["job"]
        line = f"{row['code']}  job {job['job_id'][:8]}  {str(job.get('created_utc') or '')[:16]}  {job.get('blocker_text')}"
        if args.cmd == "raise":
            line += "  raised" if raise_block(job, row["code"]) else "  already open"
        print(line)
    print(f"{len(rows)} blocked job(s) a person can act on")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
