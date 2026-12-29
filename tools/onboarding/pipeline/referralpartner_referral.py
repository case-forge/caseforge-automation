from __future__ import annotations

import json
import re
import time
import urllib.parse
from typing import Any

from onboarding.pipeline import REPO_ROOT_DIR, Context

INTAKE_LOG = REPO_ROOT_DIR / "telemetry" / "referralpartner-intake" / "intake.jsonl"
REFERRAL_STATUSES = ("inserted", "returning-client-review", "already-in-sql")
_REFERRAL_SUBJECT_RE = re.compile(r"^\s*REFERRER\s*[-–—]", re.I)


def referral_source(ctx: Context) -> str:
    from onboarding.pipeline import case_review

    def read() -> str:
        try:
            return case_review._referral_source(ctx.matter_id)
        except Exception:
            return ""

    return ctx.cached("referral-source", read)


def from_referral_partner(ctx: Context) -> bool:
    from onboarding.pipeline import case_review

    return case_review._is_referral_partner(referral_source(ctx))


def referral_reference(ctx: Context) -> str:
    found = ""
    try:
        lines = INTAKE_LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or str(row.get("status") or "") not in REFERRAL_STATUSES:
            continue
        if str(row.get("matter_id") or "").strip() == ctx.matter_id and str(row.get("message_id") or "").strip():
            found = str(row["message_id"]).strip()
    return found


def _sender(message: dict[str, Any]) -> str:
    return str((((message.get("from") or message.get("sender") or {}).get("emailAddress")) or {}).get("address") or "").strip().lower()


READ_ATTEMPTS = 3
READ_BACKOFF_SECONDS = 2.0
TRANSIENT_FAILURES = ("throttled", "timed out", "server error")


def graph_failure_kind(exc: BaseException) -> str:
    status = int(getattr(exc, "status", 0) or 0)
    if status == 404:
        return "not found"
    if status == 429:
        return "throttled"
    if status >= 500:
        return "server error"
    if status in (401, 403):
        return "refused"
    if isinstance(exc, (TimeoutError, OSError)) or (status == 0 and type(exc).__name__ == "GraphError"):
        return "timed out"
    return "unreadable"


READ_FAILED_PREFIXES = ("the mailbox could not be reached", "the mailbox refused", "the referral email could not be read")


def read_failed(why: str) -> bool:
    return str(why or "").startswith(READ_FAILED_PREFIXES)


def referral_message(ctx: Context, client) -> tuple[dict[str, Any] | None, str]:
    from email_sorter_common import REFERRALPARTNER_ADDRESSES

    reference = referral_reference(ctx)
    if not reference:
        return None, "the intake kept no reference to the referral email for this matter"
    select = "id,subject,from,sender,isDraft,conversationId"
    message, failure = None, ""
    for attempt in range(READ_ATTEMPTS):
        try:
            if reference.startswith("<"):
                rows = client.graph(
                    "GET",
                    client.mailbox_path("/messages"),
                    params={"$filter": f"internetMessageId eq '{reference.replace(chr(39), chr(39) * 2)}'", "$select": select},
                )
                message = next((r for r in (rows or {}).get("value", []) if r.get("id")), None)
            else:
                message = client.graph("GET", client.mailbox_path(f"/messages/{urllib.parse.quote(reference, safe='')}"), params={"$select": select})
            failure = ""
            break
        except Exception as exc:
            kind = graph_failure_kind(exc)
            failure = kind
            if kind not in TRANSIENT_FAILURES:
                break
            if attempt + 1 < READ_ATTEMPTS:
                time.sleep(READ_BACKOFF_SECONDS * (attempt + 1))
    if failure in TRANSIENT_FAILURES:
        return None, f"the mailbox could not be reached just now ({failure}); Case flow will try again"
    if failure == "refused":
        return None, "the mailbox refused the request (not allowed); this needs fixing, not retrying"
    if failure == "unreadable":
        return None, "the referral email could not be read just now (the mailbox answered with an error)"
    if not isinstance(message, dict) or not message.get("id"):
        return None, "the referral email is no longer where the intake found it"
    if message.get("isDraft") or _sender(message) not in {a.lower() for a in REFERRALPARTNER_ADDRESSES}:
        return None, "the email the intake recorded is not from a referrer address"
    if not _REFERRAL_SUBJECT_RE.match(str(message.get("subject") or "")):
        return None, "the email the intake recorded does not carry a referrer referral subject"
    return message, ""
