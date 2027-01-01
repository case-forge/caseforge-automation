from __future__ import annotations

import datetime as dt
import functools
import logging
import re
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

LOG = logging.getLogger(__name__)

LABEL = "seen in Sent Items"
PAGE_SIZE = 100
MAX_PAGES = 5
DEFAULT_WINDOW_DAYS = 180
SELECT = "id,internetMessageId,subject,sentDateTime,isDraft,from,sender,toRecipients,ccRecipients,hasAttachments,parentFolderId,body"

RULES: list[dict[str, str]] = [
    {"step": "email", "rule": "ws_attached_first", "to": "client", "test": "ws_attached"},
    {"step": "amend", "rule": "ws_attached_later", "to": "client", "test": "ws_attached"},
    {"step": "ws_sign", "rule": "sign_link_no_ws", "to": "client", "test": "sign_link"},
    {"step": "court_email", "rule": "application_to_court", "to": "court", "test": "court_application"},
]

_NOT_WS = re.compile(r"before-round|\.signing\.", re.I)
_APPLICATION_ATTACHMENT = re.compile(r"fl401|c100|application", re.I)
_COURT_SUBJECT = re.compile(r"^\s*without notice\b.*\bapplication for\b", re.I)




def _addr(row: Any) -> str:
    return str((((row or {}).get("emailAddress")) or {}).get("address") or "").strip().lower()


def recipients(message: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for field in ("toRecipients", "ccRecipients"):
        out += [a for a in (_addr(r) for r in message.get(field) or []) if a]
    return out


def attachment_names(message: dict[str, Any]) -> list[str]:
    return [str((a or {}).get("name") or "") for a in message.get("attachments") or []]


def _body_text(message: dict[str, Any]) -> str:
    body = message.get("body")
    return str(body.get("content") or "") if isinstance(body, dict) else str(body or "")


def _is_ws_name(name: str, surname: str) -> bool:
    low = name.lower()
    if _NOT_WS.search(low):
        return False
    if "draft witness statement" in low:
        return True
    return bool(surname) and bool(re.match(rf"ws[. _-]{re.escape(surname.lower())}.*\.(docx|pdf)$", low))


def _is_court_address(address: str) -> bool:
    from email_sorter_common import COURT_DOMAINS, any_domain_match

    return "@" in address and any_domain_match([address], COURT_DOMAINS)


def _sign_host() -> str:
    import firm_profile

    return str(firm_profile.load_profile().hostnames["sign"]).lower()


def _last_word(name: str) -> str:
    parts = [p for p in re.split(r"\s+", str(name or "").strip()) if p]
    return parts[-1] if parts else ""




def _is_signed_copy_name(name: str, surname: str) -> bool:
    return bool(surname) and name.lower() == f"ws.{surname.lower()}.pdf"


def _t_ws_attached(msg: dict[str, Any], facts: dict[str, Any]) -> bool:
    names = [n for n in attachment_names(msg) if _is_ws_name(n, facts["surname"])]
    return bool(names) and not all(_is_signed_copy_name(n, facts["surname"]) for n in names)


def _t_sign_link(msg: dict[str, Any], facts: dict[str, Any]) -> bool:
    return facts["sign_host"] in _body_text(msg).lower() and not _t_ws_attached(msg, facts)


def _t_court_application(msg: dict[str, Any], facts: dict[str, Any]) -> bool:
    return bool(_COURT_SUBJECT.match(str(msg.get("subject") or ""))) or any(
        _APPLICATION_ATTACHMENT.search(n) for n in attachment_names(msg)
    )


_TESTS: dict[str, Callable[[dict[str, Any], dict[str, Any]], bool]] = {
    "ws_attached": _t_ws_attached,
    "sign_link": _t_sign_link,
    "court_application": _t_court_application,
}




def belongs_to_matter(msg: dict[str, Any], facts: dict[str, Any], to: str) -> bool:
    subject = str(msg.get("subject") or "").lower()
    candidates: dict[str, str] = facts["candidates"]
    ref_hits = [mid for mid, ref in candidates.items() if ref and ref.lower() in subject]
    if ref_hits:
        return ref_hits == [facts["matter_id"]]
    if len(candidates) != 1:
        return False
    if to == "court":
        cases = facts.get("case_names") or [facts["case_name"]]
        return _names_case(subject, cases) and not any(_names_case(subject, forms) for forms in facts.get("same_case_names", list)())
    return facts["email"] in recipients(msg)


def _names_case(subject: str, cases: Iterable[str]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(c.lower())}(?!\w)", subject.lower()) for c in cases if c)


def _recipient_ok(msg: dict[str, Any], to: str) -> bool:
    if to == "court":
        return any(_is_court_address(a) for a in recipients(msg))
    return True




def list_sent(client: Any, since: dt.datetime) -> list[dict[str, Any]]:
    return list_sent_checked(client, since)[0]


def list_sent_checked(client: Any, since: dt.datetime) -> tuple[list[dict[str, Any]], bool]:
    url: str | None = client.mailbox_path("/mailFolders('SentItems')/messages")
    params: dict[str, str] | None = {
        "$top": str(PAGE_SIZE),
        "$orderby": "sentDateTime desc",
        "$filter": f"sentDateTime ge {since.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "$select": SELECT,
        "$expand": "attachments($select=name)",
    }
    out: list[dict[str, Any]] = []
    for _ in range(MAX_PAGES):
        if not url:
            break
        payload = client.graph("GET", url, params=params, extra_headers={"Prefer": 'outlook.body-content-type="text"'})
        params = None
        out.extend(r for r in payload.get("value") or [] if isinstance(r, dict))
        url = payload.get("@odata.nextLink")
    return out, bool(url)




def shared_matters(address: str) -> dict[str, str]:
    import agwu

    found: dict[str, str] = {}
    for cand in agwu.resolve_client(address, limit=20, caller="sent_evidence.shared_matters").matches:
        row = cand.row
        if str(row.get("client_email") or "").strip().lower() == address and row.get("matter_id") is not None:
            found[str(row["matter_id"])] = str(row.get("company_reference") or "")
    return found


def same_case_names(matter_id: str, ctx: Any) -> list[list[str]]:
    import clientdb_sql
    from onboarding.pipeline import court_common as cc

    ours, theirs = cc.surname_as_written(ctx.client_name), cc.surname_as_written(ctx.respondent)
    if not ours or not theirs:
        return []
    return [
        [f for f in (cc.full_name_title(row["client_name"], row["other_party"]), f"{ours} v {theirs}") if f]
        for row in clientdb_sql.matters_by_party_surnames(ours, theirs)
        if str(row["matter_id"]) != str(matter_id)
        and cc.surname_as_written(row["client_name"]).lower() == ours.lower()
        and cc.surname_as_written(row["other_party"]).lower() == theirs.lower()
    ]


def _matter_facts(
    matter_id: str, ctx: Any, shared_fn: Callable[[str], dict[str, str]], same_case_fn: Callable[[str, Any], list[list[str]]]
) -> dict[str, Any]:
    from onboarding.pipeline import court_common as cc

    email = str(ctx.email or "").strip().lower()
    candidates = dict(shared_fn(email)) if email else {}
    candidates[str(matter_id)] = str(ctx.company_reference or "")
    return {
        "matter_id": str(matter_id),
        "email": email,
        "surname": cc.surname_as_written(ctx.client_name) or str(ctx.surname or ""),
        "case_name": cc.case_name(ctx),
        "case_names": cc.case_name_forms(ctx),
        "candidates": candidates,
        "same_case_names": functools.cache(lambda: same_case_fn(str(matter_id), ctx)),
        "sign_host": _sign_host(),
    }




def _evidence(msg: dict[str, Any], rule: str, count: int, newest: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "message_id": str(msg.get("id") or ""),
        "internet_message_id": str(msg.get("internetMessageId") or ""),
        "sent": str(msg.get("sentDateTime") or ""),
        "latest": str((newest or msg).get("sentDateTime") or ""),
        "to": recipients(msg),
        "subject": str(msg.get("subject") or ""),
        "label": LABEL,
        "rule": rule,
        "count": count,
    }


def fetch_sent(client: Any = None, since: dt.datetime | None = None) -> dict[str, Any]:
    try:
        from email_sorter_common import is_firm_sent, sent_items_folder_id

        if client is None:
            from onboarding.pipeline import court_common as cc

            client = cc.mail_client()
        since = since or (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=DEFAULT_WINDOW_DAYS))
        sent_id = sent_items_folder_id(client)
        rows, truncated = list_sent_checked(client, since)
        messages = [
            m for m in rows if m.get("isDraft") is not True and is_firm_sent(m, sent_id) and str(m.get("sentDateTime") or "")
        ]
        messages.sort(key=lambda m: str(m.get("sentDateTime")))
        return {"messages": messages, "truncated": truncated, "readable": True}
    except Exception as exc:
        LOG.warning("sent_evidence: Sent Items not read (%s)", type(exc).__name__)
        return {"messages": [], "truncated": False, "readable": False}


def sent_evidence_checked(
    matter_id: str,
    *,
    client: Any = None,
    since: dt.datetime | None = None,
    ctx: Any = None,
    shared_fn: Callable[[str], dict[str, str]] | None = None,
    messages: dict[str, Any] | None = None,
    same_case_fn: Callable[[str, Any], list[list[str]]] | None = None,
) -> dict[str, Any]:
    try:
        batch = messages if messages is not None else fetch_sent(client, since)
        if not batch.get("readable", True):
            return {"rows": {}, "readable": False, "truncated": False}
        rows = _sent_evidence(matter_id, ctx, shared_fn or shared_matters, batch["messages"], same_case_fn or same_case_names)
        return {"rows": rows, "readable": True, "truncated": bool(batch.get("truncated"))}
    except Exception as exc:
        LOG.warning("sent_evidence: matter %s not read (%s)", matter_id, type(exc).__name__)
        return {"rows": {}, "readable": False, "truncated": False}


def sent_evidence(
    matter_id: str,
    *,
    client: Any = None,
    since: dt.datetime | None = None,
    ctx: Any = None,
    shared_fn: Callable[[str], dict[str, str]] | None = None,
    messages: dict[str, Any] | None = None,
    same_case_fn: Callable[[str, Any], list[list[str]]] | None = None,
) -> dict[str, dict[str, Any]]:
    return sent_evidence_checked(matter_id, client=client, since=since, ctx=ctx, shared_fn=shared_fn, messages=messages, same_case_fn=same_case_fn)["rows"]


def _sent_evidence(matter_id, ctx, shared_fn, messages, same_case_fn) -> dict[str, dict[str, Any]]:
    if ctx is None:
        from onboarding import pipeline

        ctx = pipeline.load_context(matter_id)
    facts = _matter_facts(matter_id, ctx, shared_fn, same_case_fn)
    if not facts["email"] and not facts["case_name"] and not any(facts["candidates"].values()):
        return {}

    out: dict[str, dict[str, Any]] = {}
    ws_hits: list[dict[str, Any]] = []
    for rule in RULES:
        test = _TESTS[rule["test"]]
        hits = [m for m in messages if _recipient_ok(m, rule["to"]) and belongs_to_matter(m, facts, rule["to"]) and test(m, facts)]
        if rule["step"] == "email":
            ws_hits = hits
            if hits:
                out["email"] = _evidence(hits[0], rule["rule"], 1)
        elif rule["step"] == "amend":
            if len(ws_hits) > 1:
                out["amend"] = _evidence(ws_hits[1], rule["rule"], len(ws_hits) - 1, ws_hits[-1])
                out["amend"]["rounds"] = [_evidence(m, rule["rule"], 1) for m in ws_hits[1:]]
        elif hits:
            out[rule["step"]] = _evidence(hits[0], rule["rule"], len(hits), hits[-1])
    return out


def steps_covered() -> Iterable[str]:
    return [r["step"] for r in RULES]
