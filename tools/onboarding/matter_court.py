#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

EMAIL_REF_TYPE = "court_email"
FINDER_EMAIL_SOURCE = "court_finder_family_email"
_EMAIL_RE = re.compile(r"^[^@\s<>\"']+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


GENERIC_COURT_WORDS = frozenset({
    "the", "of", "at", "and", "in", "court", "courts", "county", "family", "combined", "magistrates",
    "magistrate", "justice", "centre", "center", "civil", "crown", "high", "tribunal", "hearing", "cty",
    "dm", "fc", "cc", "mc",
})


def court_name_tokens(query: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", str(query or "").lower())
    return [w for w in words if w not in GENERIC_COURT_WORDS]


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", str(text or "").lower()) if w]


def text_names_the_court(text: str, tokens: list[str]) -> bool:
    words = _words(text)
    if not tokens or not words:
        return False
    if "".join(tokens) in words:
        return True
    n = len(tokens)
    return any(words[i : i + n] == tokens for i in range(len(words) - n + 1))


def address_belongs_to_court(address: str, display_name: str, tokens: list[str]) -> bool:
    local = str(address or "").split("@", 1)[0]
    return text_names_the_court(local, tokens) or text_names_the_court(display_name, tokens)


def normalise_email(value: str) -> str:
    return str(value or "").strip().strip("<>").lower()


def is_court_address(email: str) -> bool:
    from email_sorter_common import COURT_DOMAINS, any_domain_match

    clean = normalise_email(email)
    return bool(_EMAIL_RE.match(clean)) and any_domain_match([clean], COURT_DOMAINS)


def court_address_candidates(court_name: str, messages: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    from email_sorter_common import COURT_DOMAINS, any_domain_match

    tokens = court_name_tokens(court_name)
    found: dict[str, dict[str, Any]] = {}
    others: set[str] = set()
    if not tokens:
        return {"candidates": [], "other_court_addresses": 0}
    for message in messages or []:
        if not isinstance(message, Mapping):
            continue
        rows = [(message.get("from") or {}).get("emailAddress") or {}]
        for field in ("toRecipients", "ccRecipients", "bccRecipients"):
            rows.extend((row or {}).get("emailAddress") or {} for row in (message.get(field) or []))
        for row in rows:
            address = normalise_email((row or {}).get("address"))
            if not address or not any_domain_match([address], COURT_DOMAINS):
                continue
            if not address_belongs_to_court(address, str((row or {}).get("name") or ""), tokens):
                others.add(address)
                continue
            entry = found.setdefault(address, {"address": address, "domain": address.rsplit("@", 1)[-1], "message_count": 0})
            entry["message_count"] += 1
    ranked = sorted(found.values(), key=lambda c: (-c["message_count"], c["address"]))
    return {"candidates": ranked, "other_court_addresses": len(others)}


def search_court_addresses(
    court_name: str, *, search: Callable[[str], list[Mapping[str, Any]]] | None = None
) -> dict[str, Any]:
    if not court_name_tokens(court_name):
        return {"candidates": [], "other_court_addresses": 0, "error": "the recorded court name does not name a specific court"}
    try:
        if search is None:
            from agents.sos_to_court_draft import make_graph_client
            from graph_mail_safe_ops import search_messages

            client = make_graph_client()
            messages = search_messages(client, court_name, top=25)
        else:
            messages = search(court_name)
    except (Exception, SystemExit) as exc:
        return {"candidates": [], "other_court_addresses": 0, "error": f"mailbox search failed ({type(exc).__name__})"}
    return court_address_candidates(court_name, messages or [])




def _now_z() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _same_court(a: str, b: str) -> bool:
    return " ".join(str(a or "").split()).upper() == " ".join(str(b or "").split()).upper()


def recorded_court(matter_id: str) -> str:
    from documents.court_of_record import get_court

    return " ".join(str((get_court(str(matter_id)) or {}).get("court") or "").split())


def court_summary(matter_id: str) -> dict[str, Any]:
    from documents.court_of_record import get_court

    mid = str(matter_id)
    row = get_court(mid) or {}
    return {"matter_id": mid, "court": str(row.get("court") or ""), "source": str(row.get("source") or "")}


def auto_detect_court(matter_id: str) -> dict[str, Any]:
    from onboarding.pipeline import load_context
    from onboarding.pipeline import step_court_pack

    step_court_pack._record_court(load_context(str(matter_id)))
    return court_summary(matter_id)


def stored_court_email(matter_id: str, court: str) -> dict[str, str] | None:
    from clientdb_sql import get_connection

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT ref_value, source, notes FROM matter_references WHERE matter_id = ? AND ref_type = ? "
            "ORDER BY is_primary DESC, updated_utc DESC",
            (str(matter_id), EMAIL_REF_TYPE),
        )
        rows = cursor.fetchall()
    for row in rows:
        if _same_court(row[2], court):
            return {"email": normalise_email(row[0]), "source": str(row[1] or ""), "court": str(row[2] or "")}
    return None


def record_court_email(matter_id: str, email: str, *, source: str, court: str | None = None) -> dict[str, Any]:
    mid = str(matter_id or "").strip()
    address = normalise_email(email)
    if not mid:
        raise ValueError("matter_id is required to record a court email.")
    if not is_court_address(address):
        raise ValueError("Only an address at a court domain (COURT_DOMAINS) can be recorded as the court's email.")
    venue = " ".join(str(court or "").split()) or recorded_court(mid)
    if not venue:
        raise ValueError("No court is recorded for this matter; record the court before its email.")
    src = (str(source or "").strip() or "manual")[:200]
    now = _now_z()
    from clientdb_sql import get_connection

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE matter_references SET is_primary = 0, updated_utc = ? "
            "WHERE matter_id = ? AND ref_type = ? AND ref_value_normalised <> ?",
            (now, mid, EMAIL_REF_TYPE, address),
        )
        cursor.execute(
            "SELECT reference_id FROM matter_references WHERE matter_id = ? AND ref_type = ? AND ref_value_normalised = ?",
            (mid, EMAIL_REF_TYPE, address),
        )
        row = cursor.fetchone()
        if row is None:
            cursor.execute(
                "INSERT INTO matter_references ("
                " matter_id, ref_type, ref_value, ref_value_normalised, source, notes,"
                " is_primary, created_utc, updated_utc"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (mid, EMAIL_REF_TYPE, address, address, src, venue, 1, now, now),
            )
        else:
            cursor.execute(
                "UPDATE matter_references SET ref_value = ?, source = ?, notes = ?, is_primary = 1, updated_utc = ? "
                "WHERE reference_id = ?",
                (address, src, venue, now, row[0]),
            )
    return {"matter_id": mid, "court": venue, "email": address, "source": src}


def record_court_from_finder(
    matter_id: str,
    finder_court: Mapping[str, Any],
    *,
    postcode: str = "",
    service_area: str = "",
) -> dict[str, Any]:
    from documents.court_of_record import venue_from_finder_name
    from documents.court_finder import record_selected_court

    venue = venue_from_finder_name(str(finder_court.get("name") or ""))
    if not venue:
        return {"ok": False, "court": "", "email": None, "reason": "that is a pure magistrates' court, which is never recorded: pick the nearest family court instead"}
    recorded = record_selected_court(matter_id, venue, postcode=postcode, service_area=service_area)
    if not recorded.get("ok"):
        return {"ok": False, "court": venue, "email": None, "reason": str(recorded.get("message") or "court not recorded")}
    for row in finder_court.get("family_emails") or []:
        value = row.get("value") if isinstance(row, Mapping) else row
        if is_court_address(str(value or "")):
            stored = record_court_email(matter_id, str(value), source=FINDER_EMAIL_SOURCE, court=venue)
            return {"ok": True, "court": venue, "email": stored["email"], "reason": "court and its family email recorded"}
    return {"ok": True, "court": venue, "email": None, "reason": "court recorded; the finder gave no family email at a court domain"}


def _matter_case_numbers(matter_id: str) -> list[str]:
    try:
        from clientdb_sql import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT ref_value FROM matter_references WHERE matter_id = ? AND ref_type IN ('court_family', 'court_children')",
                (str(matter_id),),
            )
            return [str(r[0] or "").strip() for r in cur.fetchall() if str(r[0] or "").strip()]
    except Exception:
        return []


def get_matter_court_email(
    matter_id: str,
    *,
    mailbox_search: bool = True,
    search: Callable[[str], list[Mapping[str, Any]]] | None = None,
    sending: bool = False,
    order_codes: Iterable[str] | None = None,
) -> tuple[str | None, str]:
    mid = str(matter_id or "").strip()
    if not mid:
        return None, "No matter number was given."
    try:
        court = recorded_court(mid)
    except Exception as exc:
        return None, f"The matter's court could not be read ({type(exc).__name__})."
    if not court:
        return None, "No court is recorded for this matter."
    if sending:
        from onboarding import court_email_override

        overridden = court_email_override.address_for(court, _matter_case_numbers(mid), order_codes)
        if overridden:
            return overridden[0], overridden[1]
    try:
        stored = stored_court_email(mid, court)
    except Exception as exc:
        stored = None
        stored_error = type(exc).__name__
    else:
        stored_error = ""
    if stored and is_court_address(stored["email"]):
        return stored["email"], f"Recorded for {court} ({stored['source']})."
    base = f"No court email is recorded for {court}" + (f" (read failed: {stored_error})" if stored_error else "") + "."
    if not mailbox_search:
        return None, base
    return None, f"{base} {suggest_court_email(mid, search=search)['reason']}"


def suggest_court_email(
    matter_id: str, *, search: Callable[[str], list[Mapping[str, Any]]] | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {"suggested": None, "needs_recording": True}
    try:
        court = recorded_court(str(matter_id or "").strip())
    except Exception as exc:
        return {**out, "reason": f"The matter's court could not be read ({type(exc).__name__})."}
    if not court:
        return {**out, "reason": "No court is recorded for this matter."}
    found = search_court_addresses(court, search=search)
    candidates = [c for c in found.get("candidates") or [] if is_court_address(c["address"])]
    if len(candidates) == 1:
        only = candidates[0]
        return {
            **out,
            "suggested": only["address"],
            "reason": f"Suggested, not verified: seen with {court} on {only['message_count']} message(s) in the mailbox. A person must check it and record it.",
        }
    if len(candidates) > 1:
        return {**out, "reason": f"{len(candidates)} addresses for {court} were found in the mailbox; a person must choose and record one."}
    if found.get("error"):
        return {**out, "reason": f"No address found for {court}: the {found['error']}."}
    others = int(found.get("other_court_addresses") or 0)
    tail = f" ({others} address(es) at other courts were ignored)" if others else ""
    return {**out, "reason": f"None naming {court} was found in the mailbox{tail}."}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The matter's court email: read or record it.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    get = sub.add_parser("get", help="print the court email and why")
    get.add_argument("--matter-id", required=True)
    get.add_argument("--no-mailbox-search", action="store_true")
    rec = sub.add_parser("record", help="record an address a person has checked")
    rec.add_argument("--matter-id", required=True)
    rec.add_argument("--email", required=True)
    rec.add_argument("--source", default="manual")
    args = parser.parse_args(argv)
    if args.cmd == "get":
        email, reason = get_matter_court_email(args.matter_id, mailbox_search=not args.no_mailbox_search)
        print(json.dumps({"email": email, "reason": reason}, indent=2))
        return 0 if email else 1
    print(json.dumps(record_court_email(args.matter_id, args.email, source=args.source), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
