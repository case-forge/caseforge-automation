
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from typing import Any

from onboarding.pipeline import Context
from onboarding.pipeline import court_common as cc

TEMPLATES = {
    "order_not_received": "court-chaser-order-not-received.eml",
    "application_not_answered": "court-chaser-application-not-answered.eml",
    "hearing_date": "court-chaser-hearing-date.eml",
}


AUTO_CLASS = "court-application-chaser"
AUTO_STEP = "court_chaser"
AUTO_ROUND = 7


_DRAFT_ORDER_RE = re.compile(r"\bdraft\s+(?:\w+\s+){0,2}order\b|\border\s*[-(]?\s*draft\b", re.I)
_TO_THE_PARTIES = (
    ("The parties are yet to receive the sealed order.", "We are yet to receive the sealed order."),
    ("that the order be sent to the parties as a matter of urgency", "that the order be sent to us only, as the Applicant's solicitors, as a matter of urgency"),
)


def unfiled_draft_order(messages: list[dict[str, Any]], firm_domains: Iterable[str]) -> str:
    from onboarding.matter_court import is_court_address

    ours = {str(d).lower() for d in firm_domains}

    def address(person: Any) -> str:
        return str(((person or {}).get("emailAddress") or {}).get("address") or "").lower()

    came = ""
    for row in sorted(messages, key=lambda r: str(r.get("receivedDateTime") or "")):
        text = f"{row.get('subject') or ''} {row.get('bodyPreview') or ''}"
        sender = address(row.get("from"))
        if row.get("isDraft") or is_court_address(sender):
            continue
        to = [address(x) for x in [*(row.get("toRecipients") or []), *(row.get("ccRecipients") or [])]]
        if any(is_court_address(a) for a in to):
            if re.search(r"\border\b", text, re.I):
                return ""
        elif sender and sender.rsplit("@", 1)[-1] not in ours and _DRAFT_ORDER_RE.search(text):
            came = came or str(row.get("receivedDateTime") or "")[:10]
    return came


def names_the_matter(row: dict[str, Any], names: Iterable[str]) -> bool:
    text = f"{row.get('subject') or ''} {row.get('bodyPreview') or ''}"
    return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text, re.I) for n in names if n)


def _draft_order_not_filed(ctx: Context, since: str) -> str:
    try:
        import firm_profile
        from graph_mail_safe_ops import search_many

        queries = [q for q in (cc.court_case_number(ctx), ctx.surname) if q]
        rows = [r for r in search_many(cc.mail_client(), queries, since=since, top=50) if names_the_matter(r, queries)]
        return unfiled_draft_order(rows, firm_profile.load_profile().mail_domains)
    except Exception:
        return ""


def for_us(body: str, *, only: bool) -> str:
    for said, instead in _TO_THE_PARTIES:
        if said not in body:
            raise ValueError("the order chaser's template no longer has the sentence this replaces")
        body = body.replace(said, instead if only else instead.replace("us only, as", "us, as"))
    return body


def _on_notice(ctx: Context, day: str) -> bool:
    from onboarding.pipeline import hearings as hh

    try:
        held = [h for h in hh.all_hearings(ctx) if str(h.get("hearing_date") or "")[:10] == day]
    except Exception:
        return False
    return bool(held) and all(h.get("notice") == "on notice" and not hh.is_ex_parte(h) for h in held)


def _retire_earlier(to: str, subject: str, keep_id: str) -> None:
    if not keep_id:
        return
    try:
        from graph_mail_safe_ops import retire_ai_drafts

        retire_ai_drafts(cc.mail_client(), recipient=to, subjects=[subject], keep_id=keep_id)
    except Exception:
        pass


def draft(
    ctx: Context, kind: str, filed: dt.date, *, hearing: str = "", to_address: str = "", auto: bool = False, mail_class: str = AUTO_CLASS,
) -> dict[str, Any]:
    from documents.placeholder_check import PlaceholderInDraft
    from onboarding.pipeline import step_court_email

    if kind not in TEMPLATES:
        raise ValueError(f"unknown court chaser {kind!r}")
    if auto and not to_address:
        return {"ok": False, "summary": "No chaser drafted: an automatic chaser needs the court address the application was sent to."}
    to, reason = (to_address, "") if to_address else step_court_email.court_email(ctx)
    if not to:
        return {"ok": False, "summary": f"No chaser drafted: {reason}"}
    if not cc.case_name(ctx):
        return {"ok": False, "summary": "No chaser drafted: the respondent is not recorded on the matter."}
    if kind == "order_not_received" and not hearing:
        return {"ok": False, "summary": "No chaser drafted: the hearing date is not known."}
    subject, body = cc.load_template(TEMPLATES[kind])
    if kind == "order_not_received":
        held = dt.datetime.strptime(hearing, "%d %B %Y").date().isoformat()
        waiting = _draft_order_not_filed(ctx, held)
        if waiting:
            return {"ok": False, "summary": f"No chaser drafted: a draft order came to us on {cc.long_day(dt.date.fromisoformat(waiting))} and no email shows it going to the court. Send it to the court first."}
        body = for_us(body, only=not _on_notice(ctx, held))
    case_ref = cc.court_case_number(ctx)
    if not case_ref:
        body = cc.drop_lines(body, ["CASE_REF"])
        subject = subject.replace("{{CASE_REF}} || ", "")
    values = {"CASE_REF": case_ref, "CASE_NAME": cc.case_name(ctx), "FILED_DATE": cc.long_day(filed)}
    if kind == "order_not_received":
        values["HEARING_DATE"] = hearing
    subject = cc.fill(subject, values, escape=False)
    body = cc.fill(body, values, escape=True)
    try:
        extra = {"auto_send": True, "watch_step": AUTO_STEP, "watch_round": AUTO_ROUND, "mail_class": mail_class} if auto else {}
        made = cc.make_draft(ctx, subject=subject, html_body=body, to=[to], files=[], source="court-chaser", **extra)
    except PlaceholderInDraft as exc:
        return {"ok": False, "summary": cc.placeholder_refusal(exc)}
    _retire_earlier(to, subject, str((made or {}).get("id") or ""))
    tail = "" if case_ref else " The court case number is not on record: add it before sending."
    return {"ok": True, "summary": f"Chaser drafted to {to}. Find it in Drafts, marked AI DRAFTED. Nothing was sent.{tail}", "web_link": str((made or {}).get("webLink") or ""), "draft_id": str((made or {}).get("id") or ""), "to": to}
