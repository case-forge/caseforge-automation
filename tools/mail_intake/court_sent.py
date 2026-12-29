from __future__ import annotations

import re
from typing import Any, Callable, Mapping

SOURCE = "court email sent (seen when sent)"
_VERSUS_RE = re.compile(r"(?i)\s-?\s*(?:v|vs\.?|versus)\s*-?\s")


def _recipients(message: Mapping[str, Any]) -> list[str]:
    return [
        str(((r or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
        for r in message.get("toRecipients") or []
    ]


def _words(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9']+", str(text or "").lower().replace("’", "'"))) + " "


def _applicant_part(subject: str) -> str:
    return _VERSUS_RE.split(f" {subject} ", maxsplit=1)[0]


def matching_matters(subject: str, matters: list[Mapping[str, str]]) -> list[Mapping[str, str]]:
    part = _words(_applicant_part(subject))
    full, surname = [], []
    for matter in matters:
        name = " ".join(re.sub(r"\(.*?\)", " ", str(matter.get("client_name") or "")).split())
        parts = _words(name).split()
        if len(parts) < 2:
            continue
        if all(f" {p} " in part for p in parts):
            full.append(matter)
        elif f" {parts[-1]} " in part:
            surname.append(matter)
    return full or surname


def _recorded_court_email(matter_id: str) -> str:
    from onboarding import matter_court

    return str(matter_court.get_matter_court_email(matter_id, mailbox_search=False)[0] or "")


def _one_of(
    found: list[Mapping[str, str]], classified_matter_id: str, recipients: list[str], court_email_of: Callable[[str], str] | None
) -> tuple[list[Mapping[str, str]], str]:
    if classified_matter_id:
        same = [m for m in found if str(m.get("matter_id")) == classified_matter_id]
        if len(same) == 1:
            return same, "the mail classifier's matter"
    lookup = court_email_of or _recorded_court_email
    to = {a for a in recipients if a}
    at_court = []
    for matter in found:
        try:
            email = str(lookup(str(matter.get("matter_id"))) or "").strip().lower()
        except Exception:
            email = ""
        if email and email in to:
            at_court.append(matter)
    if len(at_court) == 1:
        return at_court, "the recorded court address"
    return found, ""


def detect(
    message: Mapping[str, Any],
    *,
    open_matters: Callable[[], list[Mapping[str, str]]] | None = None,
    is_court_address: Callable[[str], bool] | None = None,
    record: Callable[..., bool] | None = None,
    classified_matter_id: str = "",
    court_email_of: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    try:
        if not message.get("_firm_sent"):
            return {"recorded": False, "reason": "not sent by the firm"}
        if message.get("isDraft") is True:
            return {"recorded": False, "reason": "a draft"}
        if is_court_address is None:
            from onboarding.matter_court import is_court_address as _is_court

            is_court_address = _is_court
        if not any(a and is_court_address(a) for a in _recipients(message)):
            return {"recorded": False, "reason": "not to a court address"}
        from onboarding.pipeline import milestones

        subject = " ".join(str(message.get("subject") or "").split())
        if milestones.is_auto_reply({"subject": subject, "isDraft": False}):
            return {"recorded": False, "reason": "an automatic reply"}
        sent = milestones.normalise_time(message.get("sentDateTime"))
        if not sent:
            return {"recorded": False, "reason": "no send time"}
        found = matching_matters(subject, list((open_matters or milestones.open_matters)()))
        placed_by = ""
        if len(found) > 1:
            found, placed_by = _one_of(found, str(classified_matter_id or "").strip(), _recipients(message), court_email_of)
        if len(found) != 1:
            return {"recorded": False, "reason": "names no open client" if not found else "names more than one open client"}
        matter = found[0]
        joined = milestones.normalise_time(matter.get("date_joined"))
        if not joined or sent < joined:
            return {"recorded": False, "reason": "sent before the client joined", "matter_id": str(matter["matter_id"])}
        wrote = (record or milestones.record_derived)(str(matter["matter_id"]), "filed", sent, SOURCE)
        out = {"recorded": bool(wrote), "reason": "recorded" if wrote else "already has a filed time", "matter_id": str(matter["matter_id"])}
        return {**out, "placed_by": placed_by} if placed_by else out
    except Exception as exc:
        return {"recorded": False, "reason": f"error: {type(exc).__name__}"}
