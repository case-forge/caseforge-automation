#!/usr/bin/env python3
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from onboarding import new_client_categories as cats

from agents import documenso_form_titles as form_titles

NCF_PREFIX = form_titles.TITLES_BY_KIND["ncf"][0]
RIF_PREFIXES = form_titles.OPPONENT_PREFIXES


NOT_ANSWERED = frozenset({"n/a", "na", "none", "nil", "-", "--"})


def is_answered(value: object) -> bool:
    text = " ".join(str(value or "").split()).lower()
    return bool(text) and text not in NOT_ANSWERED


def answers_by_label(envelope: Mapping[str, Any]) -> dict[str, str]:
    found: dict[str, str] = {}

    def rows() -> Iterable[Mapping[str, Any]]:
        for key in ("fields", "Field"):
            for row in envelope.get(key) or []:
                if isinstance(row, Mapping):
                    yield row
        for recipient in envelope.get("recipients") or envelope.get("Recipient") or []:
            if isinstance(recipient, Mapping):
                for key in ("fields", "Field"):
                    for row in recipient.get(key) or []:
                        if isinstance(row, Mapping):
                            yield row

    for row in rows():
        meta = row.get("fieldMeta") if isinstance(row.get("fieldMeta"), Mapping) else {}
        label = str(meta.get("label") or "").strip()
        value = row.get("customText")
        if value in (None, ""):
            value = row.get("value")
        if label and is_answered(value) and label not in found:
            found[label] = " ".join(str(value).split())
    return found


def _phone(*values: object) -> str:
    from onboarding.new_client_button import NewClientError, clean_phone

    for value in values:
        try:
            number = clean_phone(value)
        except NewClientError:
            continue
        if number:
            return number
    return ""


def _address(address: object, postcode: object) -> str:
    text = " ".join(str(address or "").split()).strip(" ,")
    code = re.sub(r"\s+", "", str(postcode or "")).upper()
    if len(code) > 3:
        code = f"{code[:-3]} {code[-3:]}"
    if code:
        tail = re.compile(r"[\s,]*" + r"\s*".join(re.escape(c) for c in code.replace(" ", "")) + r"\s*$", re.IGNORECASE)
        text = tail.sub("", text).strip(" ,")
    return ", ".join(p for p in (text, code) if p)


def _unread_note(form: str, label: str, raw: object) -> str:
    return f"\n{form}, {label}: {' '.join(str(raw).split())}"


def _intake() -> Any:
    from onboarding.new_client_button import _intake_module

    return _intake_module()


def digest_ncf(matter_id: str, answers: Mapping[str, str], *, set_by: str = "new client form") -> dict[str, Any]:
    import clientdb_sql

    answers = {k: v for k, v in answers.items() if is_answered(v)}

    intake = _intake()
    notes = ""
    dob = intake._parse_dob(answers.get("Date of birth", "")) or None
    if not dob and answers.get("Date of birth"):
        notes += _unread_note("New Client Form", "Date of birth", answers["Date of birth"])
    nino = (answers.get("National Insurance number") or "").replace(" ", "").upper() or None
    phone = _phone(answers.get("Mobile number"), answers.get("Phone number"))
    if not phone:
        for label in ("Mobile number", "Phone number"):
            if answers.get(label):
                notes += _unread_note("New Client Form", label, answers[label])
    address = _address(answers.get("Address"), answers.get("Postcode")) or None
    email = (answers.get("Email") or "").lower() or None
    details = answers.get("Brief details of your matter") or ""
    matter_type = answers.get("Matter type") or ""

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT primary_person_id FROM dbo.matters WHERE matter_id = ?", int(matter_id))
        row = cur.fetchone()
        if not row:
            return {"updated": False, "reason": "matter_not_found"}
        person_id = int(row[0])
        cur.execute(
            """
            UPDATE dbo.people SET
                dob_iso = COALESCE(?, dob_iso),
                nino_canonical = COALESCE(?, nino_canonical),
                address_text = COALESCE(?, address_text),
                phone_primary = COALESCE(?, phone_primary),
                phone_digits = COALESCE(?, phone_digits),
                email_primary = COALESCE(?, email_primary),
                updated_utc = ?
            WHERE person_id = ?
            """,
            dob, nino, address, phone or None, clientdb_sql._phone_digits(phone) or None, email, intake._utc_now_iso(), person_id,
        )
        if details:
            notes += f"\nNew Client Form, matter details: {details}"
        if notes:
            cur.execute(
                "UPDATE dbo.matters SET tracker_notes = COALESCE(tracker_notes, '') || ? WHERE matter_id = ?",
                notes, int(matter_id),
            )
        conn.commit()

    pill = cats.NCF_MATTER_TYPE_FLAGS.get(matter_type.strip().lower())
    pills: list[str] = []
    if pill:
        from vergil import client_edits

        client_edits.set_flag(matter_id=str(matter_id), flag_name=pill[0], is_set=True, set_by=set_by)
        pills.append(pill[0])
    return {"updated": True, "person_id": person_id, "pills": pills, "answered": sorted(answers)}


def digest_rif(matter_id: str, answers: Mapping[str, str]) -> dict[str, Any]:
    import clientdb_sql

    answers = {k: v for k, v in answers.items() if is_answered(v)}

    name = answers.get("Their full name") or ""
    if not name:
        return {"updated": False, "reason": "no_respondent_name"}
    intake = _intake()
    address = ", ".join(p for p in (answers.get("Their home address"), answers.get("Home postcode")) if p)
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM dbo.matter_parties WHERE matter_id = ? AND role = 'Respondent'", int(matter_id))
        if cur.fetchone():
            return {"updated": False, "reason": "respondent_already_recorded"}
        notes = ""
        raw_dob = answers.get("Their date of birth (if known)", "")
        if raw_dob and not intake._parse_dob(raw_dob):
            notes += _unread_note(form_titles.OPPONENT_FORM, "Their date of birth", raw_dob)
        raw_phone = answers.get("Their phone number", "")
        phone = _phone(raw_phone)
        if raw_phone and not phone:
            notes += _unread_note(form_titles.OPPONENT_FORM, "Their phone number", raw_phone)
        wrote = intake._sql_insert_matter_party(
            cur, matter_id, role="Respondent", display_name=name,
            dob=raw_dob,
            address=address,
            phone=phone,
            email=answers.get("Their email", ""),
        )
        if notes:
            cur.execute(
                "UPDATE dbo.matters SET tracker_notes = COALESCE(tracker_notes, '') || ? WHERE matter_id = ?",
                notes, int(matter_id),
            )
        conn.commit()
    return {"updated": bool(wrote)}


def _amount(value: object) -> str:
    raw = " ".join(str(value or "").split())
    digits = raw.replace("£", "").replace(",", "").strip()
    try:
        number = float(digits)
    except ValueError:
        return raw
    return f"£{number:,.0f}" if number == int(number) else f"£{number:,.2f}"


def laif_benefits(answers: Mapping[str, str]) -> str:
    answer = (answers.get("Do you receive any benefits?") or "").strip()
    detail = answers.get("Which benefits do you receive, and how much a week or month (£)?") or ""
    if answer.lower() == "yes":
        return detail or "Yes"
    return "No" if answer.lower() == "no" else ""


def laif_property(answers: Mapping[str, str]) -> str:
    home = (answers.get("Is the property you live in rented, owned or mortgaged?") or "").strip()
    if not home:
        return ""
    bits = [f"Property: {home}"]
    owner = answers.get("Who owns the property you live in?")
    if owner:
        bits.append(f"Owner: {owner}")
    for label, name, money in (
        ("Only if you own part of it: your share of the equity (%)", "Equity", False),
        ("Current market value of the property (£), numbers only", "Value", True),
        ("Amount outstanding of any mortgage or loans secured on the property (£), numbers only", "Outstanding mortgage/loans", True),
    ):
        value = answers.get(label)
        if value:
            bits.append(f"{name}: {_amount(value) if money else value}")
    return "; ".join(bits)


def laif_property_columns(answers: Mapping[str, str]) -> dict[str, str]:
    home = (answers.get("Is the property you live in rented, owned or mortgaged?") or "").strip()
    value = (answers.get("Current market value of the property (£), numbers only") or "").strip()
    owed = (answers.get("Amount outstanding of any mortgage or loans secured on the property (£), numbers only") or "").strip()
    out = {"property": home}
    if value or owed:
        out["value_mortgage_os"] = " / ".join(x for x in (_amount(value) if value else "", _amount(owed) if owed else "") if x)
    return {k: v for k, v in out.items() if v}


def digest_laif(matter_id: str, answers: Mapping[str, str]) -> dict[str, Any]:
    import clientdb_sql
    from onboarding.pipeline import billed

    answers = {k: v for k, v in answers.items() if is_answered(v)}
    benefits, prop = laif_benefits(answers), laif_property(answers)
    if not (benefits or prop):
        return {"updated": False, "reason": "nothing_to_record"}
    is_billed, _why = billed.is_billed(str(matter_id))
    if is_billed:
        return {"updated": False, "reason": "matter_billed"}
    filled: list[str] = []
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        extra = laif_property_columns(answers)
        cur.execute("SELECT benefits_canonical, property_summary, property, value_mortgage_os FROM dbo.matters WHERE matter_id = ?", int(matter_id))
        row = cur.fetchone()
        if not row:
            return {"updated": False, "reason": "matter_not_found"}
        for column, value, current in (
            ("benefits_canonical", benefits, row[0]), ("property_summary", prop, row[1]),
            ("property", extra.get("property", ""), row[2]), ("value_mortgage_os", extra.get("value_mortgage_os", ""), row[3]),
        ):
            if value and not str(current or "").strip():
                cur.execute(f"UPDATE dbo.matters SET {column} = ? WHERE matter_id = ?", value, int(matter_id))
                filled.append(column)
        conn.commit()
    return {"updated": bool(filled), "filled": filled}
