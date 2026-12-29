#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import html
import os
import re
import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

SOURCE = "switchboard_reply"
ANSWERABLE = frozenset({"3", "6", "7"})
LOOKAHEAD_DAYS = 400


def enabled() -> bool:
    return os.getenv("SWITCHBOARD_DRAFTS", "1").strip().lower() not in ("0", "false", "no", "off")


def next_hearing(matter_id: Any, *, today: dt.date | None = None) -> dict[str, Any] | None:
    from hearing_calendar import hearing_store

    try:
        mid = int(str(matter_id).strip())
    except (TypeError, ValueError):
        return None
    start = today or hearing_store.london_today()
    rows = hearing_store.list_hearings(start.isoformat(), (start + dt.timedelta(days=LOOKAHEAD_DAYS)).isoformat(), matter_id=mid)
    live = [r for r in rows if str(r.get("status") or "scheduled") == "scheduled" and not r.get("replaced_by")]
    return live[0] if live else None


def _when(hearing: dict[str, Any]) -> str:
    from hearing_calendar import hearing_dates

    day = hearing_dates.long_label(hearing)
    time = str(hearing.get("hearing_time") or "").strip()[:5]
    return f"{day} at {time}" if re.fullmatch(r"\d{2}:\d{2}", time) else day


def _remote(hearing: dict[str, Any]) -> bool:
    mode = str(hearing.get("mode") or "").lower()
    return any(word in mode for word in ("remote", "video", "teams", "hybrid"))


def _court_words(value: Any) -> str:
    text = " ".join(str(value or "").split())
    if not text or text != text.upper():
        return text
    small = {"at", "of", "the", "and", "in"}
    return " ".join(w.lower() if i and w.lower() in small else w.capitalize() for i, w in enumerate(text.split(" ")))


def paragraphs(codes: list[str], hearing: dict[str, Any] | None) -> list[str] | None:
    if not codes or not hearing or any(code not in ANSWERABLE for code in codes):
        return None
    from onboarding.pipeline.court_common import court_in_a_sentence

    court = court_in_a_sentence(_court_words(hearing.get("court")))
    out: list[str] = []
    if "6" in codes:
        out.append(f"Your next hearing is on {_when(hearing)}" + (f", at {court}." if court else "."))
    if "3" in codes:
        if not court:
            return None
        out.append(
            f"Your case is being dealt with by {court}. Any procedural query for the court should be directed to them."
            if "6" not in codes else f"{court[:1].upper()}{court[1:]} is the court dealing with your case, so any procedural query for the court should be directed to them."
        )
    if "7" in codes:
        link = str(hearing.get("join_url") or "").strip()
        if not link or not _remote(hearing) or not re.match(r"https://", link):
            return None
        out.append(f"The link to join the hearing on {_when(hearing)} is: {html.escape(link)}")
    return out or None


def body_html(first_name: str, parts: list[str]) -> str:
    greeting = f"Dear {html.escape(first_name)}," if first_name else "Hello,"
    inner = [greeting, "Thank you for your email."] + parts + ["Please let us know if you have any other questions.", "Kind regards,"]
    return "".join(f"<p>{p}</p>" for p in inner)


def _first_name(message: dict[str, Any]) -> str:
    name = str((((message.get("from") or {}).get("emailAddress")) or {}).get("name") or "").strip()
    word = re.split(r"[\s,]+", name)[0] if name and "@" not in name else ""
    return word.title() if re.fullmatch(r"[A-Za-z'’-]{2,30}", word) else ""


def draft_for(make_client: Any, message: dict[str, Any], *, matter_id: Any, client_name: str, codes: list[str]) -> dict[str, Any]:
    try:
        if not enabled():
            return {"drafted": False, "reason": "switched off"}
        parts = paragraphs(codes, next_hearing(matter_id))
        if not parts:
            return {"drafted": False, "reason": "not answerable from what we hold"}
        import graph_mail_safe_ops as mail

        created = mail.create_reply_draft(
            make_client(), str(message["id"]), body=body_html(_first_name(message), parts),
            matter_id=str(matter_id or ""), client_name=client_name, source=SOURCE,
        )
        return {"drafted": True, "reason": "", "web_link": str(created.get("webLink") or "")}
    except Exception as exc:
        return {"drafted": False, "reason": f"{type(exc).__name__}"}
