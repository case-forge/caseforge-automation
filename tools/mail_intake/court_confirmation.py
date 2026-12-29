from __future__ import annotations

import html
import re
from typing import Any, Callable, Mapping

SENDER = "family.private.law@notifications.service.gov.uk"
SOURCE = "court service confirmation: application submitted"
_SUBJECT_RE = re.compile(r"(?i)^\s*application submitted\s*:")
_APPLICANT_RE = re.compile(
    r"(?i)\bApplicant\s*:\s*(.+?)(?=\s+(?:The(?:\s+\S+)?\s+application|Application submitted|Respondent|Reference|Case name|Court)\b|$)"
)


def _sender(message: Mapping[str, Any]) -> str:
    return str((((message.get("from") or {}).get("emailAddress")) or {}).get("address") or "").strip().lower()


def _text(message: Mapping[str, Any]) -> str:
    body = message.get("body") or {}
    raw = str(body.get("content") or message.get("bodyPreview") or "")
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", raw)).split())


def _words(name: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", re.sub(r"\(.*?\)", " ", str(name or "")).lower().replace("’", "'"))


def applicant_of(message: Mapping[str, Any]) -> str:
    if _sender(message) != SENDER or not _SUBJECT_RE.match(str(message.get("subject") or "")):
        return ""
    found = _APPLICANT_RE.search(_text(message))
    return found.group(1).strip() if found else ""


_SENT_TO_RE = re.compile(r"(?i)\bhas been sent to\s+(.+?)(?=\.(?:\s|$)|\s+The court will\b|$)")


def court_of(message: Mapping[str, Any]) -> str:
    if not applicant_of(message) or not str((message.get("body") or {}).get("content") or "").strip():
        return ""
    found = _SENT_TO_RE.search(_text(message))
    if not found:
        return ""
    from documents.court_of_record import venue_from_finder_name

    return venue_from_finder_name(found.group(1).strip())


def sync_court(
    matter_id: str,
    court: str,
    *,
    recorded: Callable[[str], str] | None = None,
    record: Callable[..., Any] | None = None,
) -> str:
    try:
        from documents import court_of_record as cor

        court = " ".join(str(court or "").split())
        if not court:
            return ""
        current = (recorded or cor.recorded_court_name)(str(matter_id))
        if current and cor.venue_from_finder_name(current).upper() == court.upper():
            return "same"
        (record or cor.record_court)(
            str(matter_id), court, source=SOURCE,
            notes=f"The court service's confirmation says the application was sent to {court}; it overrules the court first recorded ({current or 'none'}).",
        )
        return "recorded"
    except Exception:
        return ""


def matching_matters(applicant: str, matters: list[Mapping[str, str]]) -> list[Mapping[str, str]]:
    want = _words(applicant)
    if len(want) < 2:
        return []
    exact = [m for m in matters if sorted(_words(m.get("client_name", ""))) == sorted(want)]
    if exact:
        return exact
    return [m for m in matters if (have := _words(m.get("client_name", ""))) and len(have) >= 2 and all(w in want for w in have)]


def detect(
    message: Mapping[str, Any],
    *,
    open_matters: Callable[[], list[Mapping[str, str]]] | None = None,
    record: Callable[..., bool] | None = None,
    sync: Callable[[str, str], str] | None = None,
) -> dict[str, Any]:
    try:
        applicant = applicant_of(message)
        if not applicant:
            return {"recorded": False, "reason": "not a court confirmation"}
        from onboarding.pipeline import milestones

        when = milestones.normalise_time(message.get("receivedDateTime"))
        if not when:
            return {"recorded": False, "reason": "no received time"}
        found = matching_matters(applicant, list((open_matters or milestones.open_matters)()))
        if len(found) != 1:
            return {"recorded": False, "reason": "names no open client" if not found else "names more than one open client"}
        matter = found[0]
        joined = milestones.normalise_time(matter.get("date_joined"))
        if not joined or when < joined:
            return {"recorded": False, "reason": "received before the client joined", "matter_id": str(matter["matter_id"])}
        wrote = (record or milestones.record_derived)(str(matter["matter_id"]), "filed", when, SOURCE, link=str(message.get("webLink") or ""))
        court = (sync or sync_court)(str(matter["matter_id"]), court_of(message))
        return {"recorded": bool(wrote), "reason": "recorded" if wrote else "already has a filed time", "matter_id": str(matter["matter_id"]), **({"court": court} if court else {})}
    except Exception as exc:
        return {"recorded": False, "reason": f"error: {type(exc).__name__}"}


def extra_mailboxes() -> tuple[str, ...]:
    try:
        from firm_profile import load_profile

        return tuple(str(m).strip().lower() for m in load_profile().portal_filing_mailboxes if str(m).strip())
    except Exception:
        return ()


def _search_everywhere(name: str, mailboxes: tuple[str, ...] | None = None) -> list[Any]:
    import dataclasses

    from graph_mail_safe_ops import search_messages
    from onboarding.pipeline import court_common as cc

    main = cc.mail_client()
    query = f"Application submitted {name}"
    rows = [dict(r, _mailbox=str(getattr(main, "mailbox_upn", ""))) for r in search_messages(main, query, folder="inbox", top=25) or []]
    for upn in extra_mailboxes() if mailboxes is None else mailboxes:
        if upn == str(getattr(main, "mailbox_upn", "")).strip().lower():
            continue
        try:
            rows += [dict(r, _mailbox=upn) for r in search_messages(dataclasses.replace(main, mailbox_upn=upn), query, top=25) or []]
        except Exception:
            continue
    return rows


def find_with_court(ctx, joined: str, *, search: Callable[..., Any] | None = None) -> tuple[str, str, str, str]:
    from onboarding.pipeline import milestones

    name = str(getattr(ctx, "client_name", "") or "").strip()
    if not name:
        return "", "", "", ""
    rows = _search_everywhere(name) if search is None else list(search(ctx, name) or [])
    start = milestones.normalise_time(joined)
    best: tuple[str, dict[str, Any]] | None = None
    for row in rows:
        applicant = applicant_of(row)
        when = milestones.normalise_time(row.get("receivedDateTime"))
        if not applicant or not when or (start and when < start):
            continue
        if sorted(_words(applicant)) != sorted(_words(name)):
            continue
        if best is None or when < best[0]:
            best = (when, row)
    if best is None:
        return "", "", "", ""
    when, row = best
    return when, SOURCE, str(row.get("webLink") or ""), _court_from_full_message(row)


def _court_from_full_message(row: Mapping[str, Any]) -> str:
    if not row.get("id") or not row.get("_mailbox"):
        return court_of(row)
    try:
        import dataclasses

        from graph_mail_safe_ops import get_message
        from onboarding.pipeline import court_common as cc

        client = dataclasses.replace(cc.mail_client(), mailbox_upn=str(row["_mailbox"]))
        return court_of(get_message(client, str(row["id"])))
    except Exception:
        return ""


def find(ctx, joined: str, *, search: Callable[..., Any] | None = None) -> tuple[str, str, str]:
    return find_with_court(ctx, joined, search=search)[:3]
