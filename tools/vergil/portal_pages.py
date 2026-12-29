from __future__ import annotations

import datetime as dt
import re
from typing import Any

PSO_WORDING = "A Prohibited Steps Order to prevent the Respondent from removing the children from the Applicant's care."
WITNESS_STATEMENT = "Please see witness statement attached."

RELATIONSHIPS = (
    "Married or in a civil partnership",
    "Formerly married or in a civil partnership",
    "Engaged or proposed civil partnership",
    "Formerly engaged or proposed civil partnership",
    "Live together as a couple",
    "Formerly lived together as a couple",
    "Boyfriend, girlfriend or partner who does not live with them",
    "Formerly boyfriend, girlfriend or partner who has not lived with them",
    "None of the above",
)
WITHOUT_NOTICE_REASONS = (
    "There is risk of significant harm to the applicant or a relevant child, attributable to conduct of the respondent, if the order is not made immediately",
    "It is likely that the applicant will be deterred or prevented from pursuing the application if an order is not made immediately",
    "The applicant believes that the respondent is aware of the proceedings but is deliberately evading service and that the applicant or a relevant child will be seriously prejudiced by the delay in effecting substituted service",
)
SPECIAL_ARRANGEMENTS = (
    "a separate waiting room in the court building",
    "a separate entrance and exit from the court building",
    "to be shielded by a privacy screen in the courtroom",
    "to join the hearing by video link rather than in person",
)
def special_arrangements_sentence(items: Any = None) -> str:
    lines = [_t(x).rstrip(" .;") for x in (items or SPECIAL_ARRANGEMENTS) if _t(x)]
    return ("; ".join(lines)[:1].upper() + "; ".join(lines)[1:] + ".") if lines else ""


HOME_WANTS = (
    "The applicant wants to be able to stay in their home", "The applicant wants to be able to return home",
    "The applicant doesn\u2019t want the respondent to be able to enter the home", "The applicant wants to keep the respondent away from the area surrounding their home",
    "The applicant wants to limit where in their home the respondent can go",
)
HOME_ELSE = (
    "The applicant needs the respondent to pay for or contribute to repairs or maintenance to the home",
    "The applicant needs the respondent to pay for or contribute to the rent or the mortgage",
    "The applicant needs the use of the furniture or other household contents",
)
HOME_LIVES = ("The applicant", "The respondent", "The applicant\u2019s child or children", "Someone else - please specify")
HOME_EVER_LIVED = ("Yes, both of them", "Yes, the applicant", "Yes, the respondent", "No")
_PRIOR_PROCEEDINGS = re.compile(
    r"(?i)\b(?:previous|earlier|prior|old|existing|ongoing|separate)\s+(?:non-?\s?molestation|occupation|family\s+court|court|child\s+arrangements|injunction|proceedings|order)"
    r"|\b(?:was|were|been|is)\s+(?:granted|made|issued)\s+(?:a|an)\s+(?:non-?\s?molestation|occupation|injunction)"
    r"|\bnon-?\s?molestation\s+order\s+(?:was|against|in\s+(?:20|19)\d\d)"
    r"|\bundertakings?\b|\btaken\s+me\s+to\s+court\b|\b(?:court|judge'?s?)\s+decision\b|\bcourt\s+hearing\s+on\b"
)
BEHAVIOUR_APPLICANT = (
    "Being violent or threatening towards them", "Harassing or intimidating them",
    "Posting or publishing about them either in print or digitally", "Contacting them directly",
    "Causing damage to their possessions", "Causing damage to their home", "Going to their home",
    "Going near their home", "Going near their workplace",
)
BEHAVIOUR_CHILDREN = (
    "Being violent or threatening towards their child or children", "Harassing or intimidating their child or children",
    "Posting or publishing anything about their child or children in print or digitally",
    "Contacting their child or children directly without the applicant's consent",
    "Going to or near the child or child's school or nursery",
)
C100_TASKS = (
    ("Add application details", ("Type of application", "Hearing urgency")),
    ("Add people to the case", ("Applicant details", "Respondent details", "Other people in the case", "Child details", "Other children not in the case")),
    ("Relationships", ("Children and applicants", "Children and respondents", "Children and other people")),
    ("Add required details", ("Allegations of harm",)),
    ("MIAM details", ("MIAM",)),
    ("Add additional information", ("Other proceedings", "Attending the hearing", "International element", "Litigation capacity", "Welsh language requirements")),
    ("View PDF application", ("View PDF application",)),
    ("Submit and pay", ("Submit and pay",)),
)

def house_defaults(kind: str) -> dict[str, Any]:
    try:
        from firm_profile import load_profile

        return dict(load_profile().portal_defaults.get(kind) or {})
    except Exception:
        return {}


def _reasons(letters: Any) -> list[str]:
    chosen = {_t(x).lower() for x in (letters or [])}
    return [reason for letter, reason in zip("abc", WITHOUT_NOTICE_REASONS) if letter in chosen]


_POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b", re.IGNORECASE)


def _t(value: Any) -> str:
    return " ".join(str(value or "").split())


def split_address(text: str) -> dict[str, str]:
    raw = _t(text)
    found = _POSTCODE.search(raw)
    postcode = f"{found.group(1).upper()} {found.group(2).upper()}" if found else ""
    rest = _t(raw[: found.start()] + raw[found.end():]) if found else raw
    parts = [p.strip() for p in rest.split(",") if p.strip()]
    if not parts:
        return {"building": "", "line2": "", "town": "", "postcode": postcode}
    if len(parts) == 1:
        return {"building": parts[0], "line2": "", "town": "", "postcode": postcode}
    return {"building": parts[0], "line2": ", ".join(parts[1:-1]), "town": parts[-1], "postcode": postcode}


def _approx_date(value: Any) -> str:
    bits = _t(value).split("-")
    if not bits or not re.fullmatch(r"\d{4}", bits[0]):
        return ""
    month = bits[1] if len(bits) > 1 and re.fullmatch(r"\d{2}", bits[1]) else "01"
    day = bits[2] if len(bits) > 2 and re.fullmatch(r"\d{2}", bits[2]) else "01"
    return f"{bits[0]}-{month}-{day}"


def _date(iso: Any) -> dict[str, str]:
    bits = _t(iso).split("-")
    year = bits[0] if bits and re.fullmatch(r"\d{4}", bits[0]) else ""
    month = bits[1] if year and len(bits) > 1 and re.fullmatch(r"\d{1,2}", bits[1]) else ""
    day = bits[2][:2] if month and len(bits) > 2 and re.fullmatch(r"\d{1,2}", bits[2][:2]) else ""
    return {"day": day.lstrip("0") if day else "", "month": month.lstrip("0") if month else "", "year": year}


def _name(first: Any, last: Any, full: Any) -> tuple[str, str]:
    f, l = _t(first), _t(last)
    if f and l:
        return f, l
    parts = _t(full).split(" ")
    return (" ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else (_t(full), "")



def text(label: str, value: Any = "", *, note: str = "", area: bool = False, optional: bool = False) -> dict[str, Any]:
    v = _t(value) if not area else str(value or "").strip()
    return {"kind": "textarea" if area else "text", "label": label, "value": v, "copy": bool(v), "optional": optional, **({"note": note} if note else {})}


def date(label: str, iso: Any = "", *, note: str = "") -> dict[str, Any]:
    parts = _date(iso)
    return {"kind": "date", "label": label, "parts": parts, "copy": any(parts.values()), **({"note": note} if note else {})}


def select(label: str, value: Any = "", *, options: list[str] | None = None, note: str = "") -> dict[str, Any]:
    v = _t(value)
    return {"kind": "select", "label": label, "value": v, "copy": bool(v), "options": options or [], **({"note": note} if note else {})}


def radio(label: str, options: tuple[str, ...] | list[str], value: Any = "", *, note: str = "") -> dict[str, Any]:
    return {"kind": "radio", "label": label, "options": list(options), "value": _t(value), "copy": False, **({"note": note} if note else {})}


def ticks(label: str, options: tuple[str, ...] | list[str], values: list[str] | None = None, *, note: str = "") -> dict[str, Any]:
    return {"kind": "checkbox", "label": label, "options": list(options), "values": list(values or []), "copy": False, **({"note": note} if note else {})}


def yesno(label: str, value: Any = "", *, note: str = "") -> dict[str, Any]:
    return radio(label, ("Yes", "No"), value, note=note)


def page(key: str, title: str, fields: list[dict[str, Any]], *, intro: str = "", entered: bool = False) -> dict[str, Any]:
    return {"key": key, "title": title, "intro": intro, "entered": entered, "fields": fields}



_OWN_CHILD = re.compile(r"(?i)\b(?:my|our|his|her|their)\s+(?:\w+\s+){0,2}(?:child|children|son|sons|daughter|daughters|baby|babies)\b|\bpregnan|\b(?:the|both)\s+children\b")


def mentions_children(statement: str) -> bool | None:
    return bool(_OWN_CHILD.search(statement)) if _t(statement) else None


def _any_children(record: dict[str, Any]) -> dict[str, Any]:
    question = "Does the applicant have any children, have parental responsibility for any children or need to protect other children with this application?"
    if record.get("children"):
        return yesno(question, "Yes")
    mentioned = record.get("statement_mentions_children")
    if mentioned is False:
        return yesno(question, "No", note="No children on record, and the signed statement mentions none.")
    if mentioned:
        return yesno(question, "", note="The signed statement mentions a child but none is on record: check before answering.")
    return yesno(question, "", note="No children on record, and there is no signed statement to check.")


_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
_WHEN = r"(\d{1,2}/\d{1,2}/\d{4}|(?:\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?)?(?:" + "|".join(_MONTHS) + r")\s+\d{4}|(?:19|20)\d{2})"
_ABOUT = r"(?:(?:in\s+)?(?:or\s+)?around\s+|approximately\s+|about\s+|early\s+|late\s+)?"
_TOGETHER = re.compile(r"(?i)\b(?:relationship|together)\b[^.]{0,40}?\b(?:from|between)\s+" + _ABOUT + _WHEN + r"\s+(?:until|to|till|up\s+until|and)\s+" + _ABOUT + _WHEN)
_LIVED = re.compile(r"(?i)\b(?:lived\s+together|living\s+together|live\s+together|moved\s+in|cohabit\w*|we\s+lived|lived\s+with\s+(?:me|him|her|the\s+respondent)|our\s+(?:shared\s+|family\s+)?(?:home|flat|house))\b")
_WED = re.compile(r"(?i)\b(?:married|marriage|engaged|engagement|fianc\w*|civil\s+partner\w*|my\s+(?:ex[- ])?(?:husband|wife))\b")


def _iso_when(words: str) -> str:
    text = words.lower().strip()
    if m := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text):
        day, month = int(m[1]), int(m[2])
        return f"{m[3]}-{month:02d}-{day:02d}" if 1 <= month <= 12 and 1 <= day <= 31 else ""
    if m := re.fullmatch(r"(?:(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?)?([a-z]+)\s+(\d{4})", text):
        if m[2] not in _MONTHS:
            return ""
        month = _MONTHS.index(m[2]) + 1
        return f"{m[3]}-{month:02d}-{int(m[1]):02d}" if m[1] else f"{m[3]}-{month:02d}"
    return text if re.fullmatch(r"\d{4}", text) else ""


def relationship_from_statement(statement: str) -> dict[str, Any]:
    text = " ".join(_t(statement).split())
    found = _TOGETHER.search(text)
    if not found:
        return {}
    start, end = _iso_when(found[1]), _iso_when(found[2])
    if not (start and end):
        return {}
    return {"start": start, "end": end, "start_words": found[1], "end_words": found[2],
            "lived_together": bool(_LIVED.search(text)), "wed": bool(_WED.search(text))}


def _relationship_fields(record: dict[str, Any]) -> list[dict[str, Any]]:
    said = record.get("statement_relationship") or {}
    married = _t(record.get("married")).lower() == "yes" and not _t(record.get("divorce_date"))
    choice, why = (RELATIONSHIPS[0], "") if married else ("", "Not in the record: choose from the witness statement.")
    not_wed = _t(record.get("married")).lower() != "yes" and _t(record.get("lived_together")).lower() != "yes"
    if not married and not_wed and said and not said["lived_together"] and not said["wed"]:
        choice = RELATIONSHIPS[7]
        why = f"The signed statement gives a relationship from {said['start_words']} until {said['end_words']} and no living together."

    def when(label: str, key: str, held: Any) -> dict[str, Any]:
        if said:
            return date(label, _approx_date(said[key]), note=f"The signed statement says {said[key + '_words']}." + ("" if len(said[key]) == 10 else " The 1st is used where it gives no day."))
        return date(label, _approx_date(held), note="Only the year is usually known: 1 January of it.")

    wedding = [date("If married or in a civil partnership: date of the wedding or civil ceremony", record.get("marriage_date"))]
    if choice in RELATIONSHIPS[2:] and not _t(record.get("marriage_date")):
        wedding = []
    return [
        radio("Select the applicant's relationship to the respondent:", RELATIONSHIPS, choice, note=why),
        when("Relationship start (approximate if unknown)", "start", record.get("relationship_start")),
        when("Relationship end", "end", record.get("relationship_end")),
        *wedding,
    ]


def read_record(matter_id: str) -> dict[str, Any]:
    from clientdb_sql import get_connection
    from documents.court_of_record import recorded_court_name

    mid = _t(matter_id)
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT m.matter_id, m.canonical_name, m.has_c8, m.relationship_start, m.relationship_end, m.married, "
            "m.lived_together, m.divorce_date, m.marriage_date, m.company_reference, "
            "p.name_first, p.name_last, p.dob_iso, p.sex, p.address_text, p.address_line1, p.address_line2, p.address_line3, "
            "p.address_line4, p.address_postcode, p.phone_primary, p.email_primary "
            "FROM matters m LEFT JOIN people p ON p.person_id = m.primary_person_id WHERE m.matter_id = ?",
            (mid,),
        )
        row = cur.fetchone()
        if not row:
            raise LookupError("matter not found")
        cols = [d[0] for d in cur.description]
        record = dict(zip(cols, row))
        cur.execute(
            "SELECT role, display_name, name_first, name_last, dob_iso, sex, address_text, address_line1, address_line2, "
            "address_line3, address_line4, address_postcode, phone_primary, email_primary FROM matter_parties WHERE matter_id = ?",
            (mid,),
        )
        pcols = [d[0] for d in cur.description]
        record["parties"] = [dict(zip(pcols, r)) for r in cur.fetchall()]
        cur.execute("SELECT child_name, name_first, name_last, dob_iso, gender, parental_responsibility FROM matter_children WHERE matter_id = ? ORDER BY dob_iso", (mid,))
        ccols = [d[0] for d in cur.description]
        record["children"] = [dict(zip(ccols, r)) for r in cur.fetchall()]
    if not _t(record.get("sex")):
        record["sex"] = _party(record, "applicant").get("sex")
    statement = statement_text(mid)
    record["in_refuge"] = refuge_answer(mid, statement)
    record["other_proceedings"] = other_proceedings_answer(statement)
    record["undertaking"] = bool(re.search(r"(?i)\bundertakings?\b", statement or ""))
    record["statement_mentions_children"] = mentions_children(statement)
    record["statement_relationship"] = relationship_from_statement(statement)
    record["court"] = recorded_court_name(mid)
    import matter_orders

    record["orders"] = list(matter_orders.resolve_matter_orders(mid).codes)
    return record


def _party(record: dict[str, Any], role: str) -> dict[str, Any]:
    return next((p for p in record.get("parties", []) if _t(p.get("role")).lower() == role), {})


def _addr(entity: dict[str, Any]) -> dict[str, str]:
    postcode = _t(entity.get("address_postcode"))
    building = _t(entity.get("address_line1"))
    if _t(entity.get("address_text")).lower() == "unknown" and not building:
        return {"building": "", "line2": "", "town": "", "postcode": ""}
    if building and postcode:
        return {"building": building, "line2": _t(entity.get("address_line2")), "town": _t(entity.get("address_line3")) or _t(entity.get("address_line4")), "postcode": postcode}
    return split_address(entity.get("address_text") or "")


GENDERS = ("Female", "Male", "They identify in another way")


def _gender(sex: Any) -> str:
    return {"female": "Female", "male": "Male"}.get(_t(sex).lower(), "")


def _orders(record: dict[str, Any]) -> set[str]:
    return {_t(c).upper() for c in record.get("orders") or [] if _t(c)}



FL401_COURTS = (
    "Aberystwyth Justice Centre", "Aldershot Justice Centre", "Barnet Civil and Family Centre", "Barnsley Law Courts", "Basingstoke County",
    "Blackwood Civil and Family Court", "Bournemouth Combined Court", "Brentford County and Family Court", "Bury St Edmunds County Court and Family Court",
    "Caernarfon Justice Centre", "Cardiff Civil and Family Justice Centre", "Carmarthen County Court and Family Court", "Chelmsford County and Family Court",
    "Coventry Combined Court Centre", "Dartford County Court and Family Court", "Derby Combined Court Centre", "Doncaster Justice Centre",
    "Dudley County (and Magistrates\u2019) Court", "East London Family Court", "Edmonton County Court and Family Court", "Exeter Combined Court Centre",
    "Gloucestershire Family and Civil Court", "Grimsby Combined Court Centre", "Haverfordwest County and Family", "Ipswich County Court and Family Hearing Centre",
    "Isle of Wight Combined (and Magistrates) Court", "Kingston upon Thames County Court", "Kingston-upon-Hull Combined Court Centre",
    "Lincoln County Court and Family Court", "Llanelli Law Courts", "Mansfield Magistrates' and County Court", "Medway County Court and Family Court",
    "Merthyr Tydfil Combined Court Centre", "Newcastle Civil & Family Courts and Tribunals Centre", "Newport (South Wales) County Court and Family Court",
    "Nottingham County Court and Family Court (and Crown)", "Nottingham Magistrates\u2019 Court /Nottingham Justice Centre", "Peterborough Combined Court Centre",
    "Pontypridd County Court and Family Court", "Port Talbot Justice Centre", "Portsmouth Combined Court Centre", "Prestatyn Justice Centre",
    "Sheffield Family Hearing Centre", "Southampton Combined Court Centre", "Southend Court House: County Court and Family Court and Magistrates\u2019 Court",
    "Swansea Civil Justice Centre", "Telford Justice Centre", "Uxbridge County Court and Family Court", "Walsall County and Family Court",
    "West London Family Court", "Weymouth Combined Court", "Willesden County Court and Family Court", "Winchester Combined Court Centre",
    "Wolverhampton Combined Court Centre", "Wrexham Law Courts",
)
C100_COURTS = (
    "Southampton", "Gloucester", "Exeter", "Swansea", "Neath", "Llanelli", "Aberystwyth", "Haverfordwest", "Coventry", "Lincoln County Court",
    "Peterborough", "Medway", "Newcastle", "Hull", "East London", "Chelmsford", "Carmarthen", "Wolverhampton", "Basingstoke", "Bournemouth",
    "Caernarfon", "Cardiff", "Derby", "Newport", "Nottingham", "Portsmouth", "Sheffield", "West London", "Wrexham",
)
_COURT_FILLER = {"county", "court", "courts", "and", "family", "combined", "centre", "center", "justice", "magistrates", "civil", "law", "hearing", "the", "of",
                 "upon", "crown", "house", "tribunals", "south", "wales", "in", "at"}
_FINDER_SLUG = {"c100": "childcare-arrangements", "fl401": "domestic-abuse"}
_FINDER_CACHE: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}


def court_key(name: str) -> str:
    words = re.findall(r"[a-z0-9]+", _t(name).lower().replace("\u2019", "").replace("'", ""))
    return " ".join(w for w in words if w not in _COURT_FILLER)


def _nearest_courts(postcode: str, route_id: str, finder: Any = None) -> list[dict[str, Any]]:
    import time

    slug = _FINDER_SLUG[route_id]
    cached = _FINDER_CACHE.get((postcode, slug))
    if cached and time.monotonic() - cached[0] < 600:
        return cached[1]
    try:
        if finder is None:
            from documents.court_finder import find_nearest_courts as finder
        result = finder(postcode, slug, limit=60, detail_limit=0)
        rows = [{"name": _t(c.get("name")), "miles": c.get("distance_miles")} for c in (result.get("courts") or []) if _t(c.get("name"))] if result.get("ok") else []
    except Exception:
        rows = []
    if rows:
        _FINDER_CACHE[(postcode, slug)] = (time.monotonic(), rows)
    return rows


def court_advice(postcode: str, recorded: str, route_id: str, listed: tuple[str, ...] = (), *, finder: Any = None) -> dict[str, Any]:
    rows = _nearest_courts(postcode, route_id, finder) if postcode else []
    if not rows:
        keys = {court_key(c): c for c in listed}
        words = set(court_key(recorded).split())
        on_record = next((name for key, name in keys.items() if set(key.split()) <= words), "") if words else ""
        if on_record:
            return {"pick": on_record, "pick_miles": None, "nearest": "", "nearest_miles": None,
                    "note": f"The court on record is {recorded} and it is on the portal's list: pick it. The court finder did not answer, so no distance is shown."}
        return {"pick": "", "pick_miles": None, "nearest": "", "nearest_miles": None, "note": "The nearest court could not be worked out: the client has no postcode on record, or the court finder did not answer."}
    nearest = rows[0]
    keys = {court_key(c): c for c in listed}
    pick = nearest
    on_list = True
    if listed:
        def listed_key(name: str) -> str:
            words = set(court_key(name).split())
            return next((k for k in keys if set(k.split()) <= words), "")

        on_record = _t(recorded) and listed_key(recorded)
        found = next((r for r in rows if listed_key(r["name"]) == on_record), None) if on_record else None
        found = found or next((r for r in rows if listed_key(r["name"])), None)
        if found is None:
            return {"pick": "", "pick_miles": None, "nearest": nearest["name"], "nearest_miles": nearest["miles"],
                    "note": f"None of the 60 nearest courts is on this list. The nearest court is {nearest['name']}."}
        pick = dict(found, name=found["name"] if route_id != "fl401" else keys[listed_key(found["name"])])
        on_list = bool(listed_key(nearest["name"]))
    def miles(m: Any) -> str:
        try:
            return f"{float(m):.1f} miles"
        except (TypeError, ValueError):
            return "distance unknown"
    note = f"Nearest court to the client's postcode: {nearest['name']}, {miles(nearest['miles'])}."
    if listed and not on_list:
        note += f" It is not on the portal's list. Pick {pick['name']}, the nearest that is ({miles(pick['miles'])})."
        if _t(recorded):
            note += f" The court on record is {recorded}: if it has told you to use the portal, ask which court to select before choosing another."
    elif listed and pick["name"] != nearest["name"]:
        note += f" The court on record is {recorded} and it is on the portal's list ({miles(pick['miles'])}): pick that."
    elif listed:
        note += " It is on the portal's list: pick it."
    else:
        note += " The portal's full list for this route has not been screenshotted: pick the same court if it is there."
    return {"pick": pick["name"], "pick_miles": pick["miles"], "nearest": nearest["name"], "nearest_miles": nearest["miles"], "note": note}


def _court_page(record: dict[str, Any], route_id: str, key: str) -> dict[str, Any]:
    addr = _addr(record)
    listed = FL401_COURTS if route_id == "fl401" else C100_COURTS
    advice = court_advice(addr["postcode"], _t(record.get("court")), route_id, listed)
    if not advice["pick"] and route_id == "c100":
        advice = court_advice(addr["postcode"], _t(record.get("court")), "fl401", listed)
    fl401 = route_id == "fl401"
    court = select("Select the email address of the family court you want this application to go to", advice["pick"], options=[], note=advice["note"])
    court["copy"] = False
    return page(key, "Solicitor application: type and court", [
        radio("Which application are you applying for?", ("C100 Child Arrangements Application", "FL401 Non-Molestation &/or Occupation Order Application"),
              "FL401 Non-Molestation &/or Occupation Order Application" if fl401 else "C100 Child Arrangements Application"),
        yesno("Did you receive the case from CourtNav?", "No", note="Our cases come from referrer, never CourtNav."),
        ticks("Confidentiality statement: I understand that information should be marked as confidential if it is to be kept private.", ["I understand"], ["I understand"]),
        court,
    ])


def profile_sot(which: str) -> str:
    try:
        import firm_profile

        return str(getattr(firm_profile.load_profile(), f"statement_of_truth_{which}", "") or "")
    except Exception:
        return ""


def _firm() -> dict[str, str]:
    try:
        import firm_profile

        profile = firm_profile.load_profile()
        words = _t(profile.legal_rep_name).split(" ")
        return {
            "first": " ".join(words[:-1]) if len(words) > 1 else _t(profile.legal_rep_name), "last": words[-1] if len(words) > 1 else "",
            "email": _t(profile.legal_rep_email), "phone": re.sub(r"\s+", "", _t(profile.legal_rep_phone)), "organisation": _t(profile.legal_rep_firm),
            "address": ", ".join(x for x in (_t(profile.legal_rep_address_building), _t(profile.legal_rep_address_line2), _t(profile.legal_rep_address_town), _t(profile.legal_rep_address_county), _t(profile.legal_rep_postcode)) if x),
        }
    except Exception:
        return {"first": "", "last": "", "email": "", "phone": "", "organisation": "", "address": ""}


def _solicitor_fields(record: dict[str, Any]) -> list[dict[str, Any]]:
    firm = _firm()
    return [
        text("Representative's first name", firm["first"], optional=True), text("Representative's last name", firm["last"], optional=True),
        text("Email address", firm["email"], optional=True), text("Telephone number", firm["phone"], optional=True),
        text("Solicitor reference", record.get("company_reference"), optional=True),
        text("Search for an organisation", firm["organisation"], optional=True,
             note="Type this, then pick the result whose address matches the one below. The button beside it says Select until you have picked: press Select. Once picked it says Clear."),
        text("Organisation address (to tell the search results apart)", firm["address"], optional=True),
    ]


def _respondent_contact_fields(resp: dict[str, Any]) -> list[dict[str, Any]]:
    email, phone = _t(resp.get("email_primary")), _t(resp.get("phone_primary"))
    fields = [yesno("Can you provide their email address?", "Yes" if email else "No")]
    if email:
        fields += [text("Email address", email, optional=True), yesno("Do you need to keep their email address confidential?", "No")]
    fields.append(yesno("Can you provide a contact number?", "Yes" if phone else "No"))
    if phone:
        fields += [text("Contact Number", phone, optional=True), yesno("Do you need to keep their contact number confidential?", "No")]
    return fields


def _applicant_contact_fields(record: dict[str, Any], *, confidential: str) -> list[dict[str, Any]]:
    email, phone = _t(record.get("email_primary")), _t(record.get("phone_primary"))
    fields = [yesno("Can you provide their email address?", "Yes" if email else "No")]
    if email:
        fields += [text("Email address", email), yesno("Do you need to keep their email address confidential?", confidential)]
    fields.append(text("Contact Number", phone))
    if phone:
        fields.append(yesno("Do you need to keep their contact number confidential?", confidential))
    return fields


def _c100_party_address(addr: dict[str, str], *, who: str, confidential: str, five_years: str) -> list[dict[str, Any]]:
    return [
        text("Enter a UK postcode", addr["postcode"], note="Press Find address, then pick the address from the Select an address dropdown."),
        select("Select an address", " ".join(x for x in (addr["building"], addr["line2"], addr["town"]) if x)),
        text("Building and Street", addr["building"]), text("Address Line 2", addr["line2"], optional=True),
        text("Address Line 3", "", optional=True), text("Town or City", addr["town"], optional=True),
        text("County", "", optional=True), text("Postcode/Zipcode", addr["postcode"], optional=True), text("Country", "United Kingdom", optional=True),
        yesno("Do you need to keep the address confidential?" if who == "respondent" else "Do you need to keep their address confidential?", confidential),
        radio(f"Has {who} lived at this address for less than 5 years?", ("Yes", "No", "Don't know") if who == "respondent" else ("Yes", "No"), five_years),
    ]


C100_ORDERS = ("Child Arrangements Order", "Prohibited Steps Order", "Specific Issue Order")
MIAM_REASONS = ("Domestic abuse", "Child protection concerns", "Urgency", "Previous attendance of a MIAM or non-court dispute resolution", "Other")
MIAM_DA_EVIDENCE = (
    "Evidence that a prospective party has been arrested for a relevant domestic abuse offence.",
    "Evidence of a relevant police caution for a domestic abuse offence.",
    "Evidence of relevant criminal proceedings for a domestic abuse offence which have not concluded.",
    "Evidence of a relevant conviction for a domestic abuse offence.",
    "A court order binding a prospective party over in connection with a domestic abuse offence.",
    "A domestic violence protection notice issued under section 24 of the Crime and Security Act 2010 against a prospective party.",
    "A letter from an officer employed by a local authority or housing association (or their equivalent in Scotland or Northern Ireland) for the purpose of supporting tenants containing- (i) a statement to the effect that, in their reasonable professional judgment, a person with whom a prospective party is or has been personally connected to is, or is at risk of being, a victim of domestic abuse by that prospective party; (ii) a description of the specific matters relied upon to support that judgment; and (iii) a description of the support they provided to the victim of domestic abuse or the person at risk of domestic abuse by that prospective party.",
    "A letter which- (i) is from an organisation providing domestic abuse support services, which letter confirms that it- (a) is situated in the United Kingdom, (b) has been operating for an uninterrupted period of six months or more; and (c) provided a prospective party with support in relation to that person\u2019s needs as a victim, or a person at risk, of domestic abuse; and (ii) contains- (a) a statement to the effect that, in the reasonable professional judgment of the author of the letter, the prospective party is, or is at risk of being, a victim of domestic abuse; (b) a description of the specific matters relied upon to support that judgment; (c) a description of the support provided to the prospective party; and (d) a statement of the reasons why the prospective party needed that support.",
    "A letter or report from an organisation providing domestic abuse support services in the United Kingdom confirming- (i) that a person with whom a prospective party is or was personally connected was refused admission to a refuge; (ii) the date on which they were refused admission to the refuge; and (iii) they sought admission to the refuge because of allegations of domestic abuse by the prospective party referred to in paragraph (i).",
    "A letter from a public authority confirming that a person with whom a prospective party is or was personally connected, was assessed as being, or at risk of being, a victim of domestic abuse by that prospective party (or a copy of that assessment).",
    "A letter from the Secretary of State for the Home Department confirming that a prospective party has been granted leave to remain in the United Kingdom as a victim of domestic abuse.",
    "Evidence which demonstrates that a prospective party has been, or is at risk of being, the victim of domestic abuse by another prospective party in the form of abuse which relates to financial matters.",
)
MIAM_URGENCY = (
    "There is risk to the life, liberty or physical safety of the prospective applicant or his or her family or his or her home.",
    "Any delay caused by attending a MIAM would cause a risk of harm to a child.",
    "Any delay caused by attending a MIAM would cause a risk of unlawful removal of a child from the United Kingdom, or a risk of unlawful retention of a child who is currently outside England and Wales.",
    "Any delay caused by attending a MIAM would cause a significant risk of a miscarriage of justice.",
    "Any delay caused by attending a MIAM would cause significant financial hardship to the prospective applicant.",
    "Any delay caused by attending a MIAM would cause irretrievable problems in dealing with the dispute (including the irretrievable loss of significant evidence).",
    "There is a significant risk that in the period necessary to schedule and attend a MIAM, proceedings relating to the dispute will be brought in another state in which a valid claim to jurisdiction may exist, such that a court in that other State would be seized of the dispute before a court in England and Wales.",
)
MIAM_OTHER_GROUNDS = (
    "The application would be made without notice (Paragraph 5.1 of Practice Direction 18A sets out the circumstances in which applications may be made without notice)",
    "A child is one of the prospective parties.",
    "(i) The prospective applicant is not able to attend a MIAM online or by video-link and an explanation of why this is the case is provided to the court using the text box provided; and (ii) the prospective applicant has contacted as many authorised family mediators as have an office within 15 miles of his or her home (or 5 of them if there are 5 or more mediators), and all of them have stated that they are not available to conduct a MIAM within 15 business days of the date of contact.",
    "(i) The prospective applicant is not able to attend a MIAM online or by video-link and an explanation of why this is the case is provided to the court using the text box provided; and (ii) the prospective applicant is subject to a disability or other inability that would prevent attendance in person at a MIAM unless appropriate facilities can be offered by an authorised mediator; and (iii) the prospective applicant has contacted as many authorised family mediators as have an office within 15 miles of his or her home (or 5 of them if there are 5 or more mediators), and all have stated that they are unable to provide such facilities.",
    "(i) The prospective applicant is not able to attend a MIAM online or by video-link; and (ii) there is no authorised family mediator with an office within 15 miles of the prospective applicant\u2019s home.",
)
ABUSE_TYPES = ("Physical abuse", "Psychological abuse", "Sexual abuse", "Emotional abuse", "Financial abuse")


def _behaviour_fields(*, child: bool) -> list[dict[str, Any]]:
    lead = [yesno("Are all the children in the application at risk from this behaviour?", "")] if child else [radio("Type of abuse", ABUSE_TYPES, "")]
    return lead + [
        text("Describe the nature of the behaviour, what happened and who was involved.", "", area=True, optional=True),
        text("When did the behaviour start and how long did it continue? (Does not need to be exact date and indicate if abuse is ongoing).", "", optional=True),
        yesno("Did the applicant seek help?", ""),
        text("Who did they seek help from, and what they did to help?", "", area=True, optional=True),
    ]


def _lives_with(record: dict[str, Any], addr: dict[str, str]) -> str:
    first, last = _name(record.get("name_first"), record.get("name_last"), record.get("canonical_name"))
    place = ", ".join(x for x in (addr["building"], addr["line2"], addr["postcode"].replace(" ", "")) if x)
    return f"{first} {last} - {place}".strip(" -")


def _c100_child_fields(record: dict[str, Any], orders: set[str], applicant_addr: dict[str, str]) -> list[dict[str, Any]]:
    resp = _party(record, "respondent")
    out: list[dict[str, Any]] = []
    for i, child in enumerate(record.get("children") or [], 1):
        first, last = _name(child.get("name_first"), child.get("name_last"), child.get("child_name"))
        pr = _t(child.get("parental_responsibility")).upper() == "PR"
        holders = []
        if pr:
            holders = [("Child's mother" if _t(record.get("sex")).lower() == "female" else "Child's father" if _t(record.get("sex")).lower() == "male" else "")]
            holders.append("Child's father" if _t(resp.get("sex")).lower() == "male" else "Child's mother" if _t(resp.get("sex")).lower() == "female" else "")
        gender = _gender(child.get("gender"))
        out += [
            text(f"Child {i}: first name(s)", first, optional=True), text(f"Child {i}: last name", last, optional=True),
            date(f"Child {i}: date of birth", child.get("dob_iso")),
            radio(f"Child {i}: gender", GENDERS, gender, note="" if gender else "Not in the record: not answered here."),
            ticks(f"Child {i}: order applied for", C100_ORDERS, ["Prohibited Steps Order"] if "PSO" in orders else []),
            text(f"Child {i}: state who has parental responsibility for the child and how they have parental responsibility",
                 ", ".join(h for h in holders if h) + ("." if any(holders) else ""), area=True),
            select(f"Child {i}: who does the child live with most of the time?", _lives_with(record, applicant_addr) if pr else "",
                   note="The applicant, as the Prohibited Steps wording puts the children in her care. The portal offers the name only once the applicant has been added."),
        ]
    out += [
        radio("Are any of the children known to the local authority children's services?", ("Yes", "No", "Don't know"), ""),
        radio("Are any of the children the subject of a child protection plan?", ("Yes", "No", "Don't know"), ""),
    ]
    return out or [text("Children", "", note="No child is recorded for this matter.")]


def _c100_child_relationship(record: dict[str, Any], *, who: str) -> list[dict[str, Any]]:
    entity = _party(record, "respondent") if who == "respondent" else record
    first, last = _name(entity.get("name_first"), entity.get("name_last"), entity.get("display_name") if who == "respondent" else entity.get("canonical_name"))
    full = f"{first} {last}".strip()
    sex = _t(entity.get("sex")).lower()
    relationship = "Mother" if sex == "female" else "Father" if sex == "male" else ""
    out: list[dict[str, Any]] = []
    for i, child in enumerate(record.get("children") or [], 1):
        out += [
            text(f"{who.capitalize()} {i}: {who}'s full name (the portal shows it)", full, optional=True),
            text(f"{who.capitalize()} {i}: child's name (the portal shows it)", _t(child.get("child_name")), optional=True),
            select(f"{who.capitalize()} {i}: what is the {who}'s relationship to the child?", relationship),
            yesno(f"{who.capitalize()} {i}: does the child live with this person?", ""),
        ]
    return out or [text("Children", "", note="No child is recorded for this matter.")]


def c100_pages(record: dict[str, Any]) -> list[dict[str, Any]]:
    orders = _orders(record)
    c8 = bool(record.get("has_c8"))
    first, last = _name(record.get("name_first"), record.get("name_last"), record.get("canonical_name"))
    resp = _party(record, "respondent")
    rfirst, rlast = _name(resp.get("name_first"), resp.get("name_last"), resp.get("display_name"))
    caddr, raddr = _addr(record), _addr(resp)
    return [
        _court_page(record, "c100", "c100SolicitorCreate"),
        page("typeOfApplication", "Type of application", [
            ticks("What order(s) are you applying for?", ["Child Arrangements Order", "Prohibited Steps Order", "Specific Issue Order"],
                  ["Prohibited Steps Order"] if "PSO" in orders else []),
            text("Provide more information on the type of order you are requesting", PSO_WORDING if "PSO" in orders else "", area=True,
                 note="For example: does the order detail who the child will live with, or how often they will spend time with a parent."),
            yesno("Do you have a draft consent order?", "No"),
            radio("Have you applied to the court for permission to make this application?",
                  ("Yes", "No, permission is not required", "No, permission now sought"), "No, permission is not required"),
            text("Why are you making this application?", WITNESS_STATEMENT, area=True),
        ]),
        page("hearingUrgency", "Hearing urgency", [
            yesno("Is this case urgent?", ""),
            text("Set out how soon the case needs to be heard in days and hours, and give the reason for the urgency.", ""),
            text("What efforts have you made to notify each respondent of the application?", "", optional=True),
            yesno("Do you need a without notice hearing?", ""),
            text("Set out the reasons for the application to be considered without notice. This information must be provided - if reasons are not given, the case will not be heard without notice.", "", area=True),
            yesno("Do you require a hearing with reduced notice?", ""),
            yesno("Are respondents aware of proceedings?", ""),
        ]),
        page("applicantDetails", "Applicant details", [
            text("First name(s)", first), text("Last name", last), text("Previous name (if any)", "", optional=True),
            date("Date of birth", record.get("dob_iso")),
            radio("Gender", GENDERS, _gender(record.get("sex"))),
            text("Place of birth (town)", ""),
            yesno("Does the applicant currently live in a refuge?", record.get("in_refuge", ""), note="Yes only when the signed statement says they are in one now; a planned move to one is No."),
            *_c100_party_address(caddr, who="applicant", confidential="Yes" if c8 else "", five_years=""),
            *_applicant_contact_fields(record, confidential="Yes" if c8 else ""),
            *_solicitor_fields(record),
        ], intro="Solicitor's details are at the foot of the page."),
        page("respondentDetails", "Respondent details", [
            text("First name(s)", rfirst, optional=True), text("Last name", rlast, optional=True), text("Previous name (if any)", "", optional=True),
            yesno("Is date of birth known?", "Yes" if _t(resp.get("dob_iso")) else ""),
            date("Date of birth", resp.get("dob_iso")),
            radio("Gender", GENDERS, _gender(resp.get("sex"))),
            yesno("Is place of birth known?", ""),
            radio("Do they live in a refuge?", ("Yes", "No", "I don't know"), ""),
            yesno("Do you know their current address?", "Yes" if raddr["postcode"] or raddr["building"] else ""),
            *_c100_party_address(raddr, who="respondent", confidential="", five_years=""),
            *_respondent_contact_fields(resp),
            radio("Do they have legal representation?", ("Yes", "No", "Don't know"), ""),
        ]),
        page("childDetails", "Child details", _c100_child_fields(record, orders, caddr), intro="One block per child. Use Add new child for the next."),
        page("otherChildren", "Other children not in the case", [
            yesno("Do you or respondents have other children who are not part of this application?", ""),
        ]),
        page("childrenApplicants", "Children and applicants", _c100_child_relationship(record, who="applicant"),
             intro="If any applicants aren't displayed, add them in Applicant details. Do not use Add new to include applicants."),
        page("childrenRespondents", "Children and respondents", _c100_child_relationship(record, who="respondent"),
             intro="If any respondents aren't displayed, add them in Respondent details. Do not use Add new to include respondents."),
        page("allegationsOfHarm", "Allegations of harm", [
            yesno("Are there allegations of harm?", ""),
            yesno("Any form of domestic abuse towards the applicant", ""),
            yesno("Child abuse towards the children in this application", ""),
            yesno("Child abduction", ""),
            yesno("Drugs, alcohol or substance abuse?", ""),
            yesno("Other safety or welfare concerns?", ""),
            yesno("Orders: non-molestation order", ""), yesno("Orders: occupation order", ""),
            yesno("Orders: forced marriage protection order", ""), yesno("Orders: restraining order", ""),
            yesno("Orders: other injunctive order", ""), yesno("Orders: undertaking in place of order", ""),
        ], intro="Filling this section means no separate C1A is needed. Are there allegations that the child(ren) or applicant(s) have experienced, or are at risk of experiencing, harm from any of the following by any person who has had contact with the child? Has the applicant had (or does the applicant currently have) any of these orders?"),
        page("domesticAbuseBehaviours", "Domestic abuse - Behaviours", _behaviour_fields(child=False),
             intro="Give a short description of what happened and any relevant information so the court can decide what needs to be done. Use Add new for another behaviour."),
        page("childAbuseBehaviours", "Child abuse - Behaviours", [
            ticks("Type of abuse", ABUSE_TYPES, []),
        ], intro="Give a short description of what happened and any relevant information so the court can decide what needs to be done."),
        page("childAbusePhysical", "Child abuse - Physical abuse", _behaviour_fields(child=True),
             intro="Give short description of what happened and any relevant information so the court can decide what needs to be done. The portal gives one page for each type of abuse ticked on the page before."),
        page("otherConcerns", "Other concerns", [
            text("What steps or orders does the applicant want the court to take or make to protect the safety of the child(ren) and/or themselves?", "", area=True),
            yesno("Do you agree to the child(ren) spending unsupervised time with the other person(s) in receipt of this form?", ""),
            yesno("Do you agree to the child(ren) spending supervised time with the other person(s) in receipt of this form?", ""),
            yesno("Do you agree to the child having other forms of contact with the other person in receipt of this form? (by telephone, text, email, social media)", ""),
        ], intro="Child contact is the second heading on this page."),
        page("miam", "MIAM", [
            yesno("Has any application been made for a care order, a supervision order, an emergency protection order or an order requiring someone to disclose where a child is or to deliver the child to another person and which: a) is still going on? or b) has finished but the order is still in place?", ""),
            yesno("Has the applicant attended a Mediation Information & Assessment Meeting (MIAM)?", ""),
            yesno("Is the applicant claiming exemption from the requirement to attend a MIAM ?", ""),
        ]),
        page("miamExemptionReasons", "MIAM exemption: why not attending", [
            ticks("Why is the applicant not attending a MIAM? Select all reasons that apply", MIAM_REASONS, []),
        ]),
        page("miamDomesticAbuse", "MIAM exemption: domestic abuse evidence", [
            ticks("What evidence of domestic abuse does the applicant have? Select all evidence that applies", MIAM_DA_EVIDENCE, [],
                  note="The portal's list is longer than this one: options between the sixth and seventh have not been screenshotted yet."),
            yesno("Can you provide evidence?", ""),
            text("Upload evidence: file to upload", "", note="The file goes in with Choose File. Nothing to copy but the name."),
        ]),
        page("miamUrgency", "MIAM exemption: urgency", [
            radio("Why must the application be made urgently? Select one", MIAM_URGENCY, ""),
        ]),
        page("miamOtherGrounds", "MIAM exemption: other grounds", [
            radio("What other grounds of exemption apply? Select one", MIAM_OTHER_GROUNDS, "",
                  note="The portal lists more options after these five; they have not been screenshotted yet."),
        ]),
        page("c100OtherProceedings", "Other proceedings", [
            radio("Are there previous or ongoing proceedings for the child(ren)?", ("Yes", "No", "Don't know"), record.get("other_proceedings") or "Don't know",
                  note="Yes only when the statement speaks of earlier orders or proceedings; otherwise Don't know."),
            *_other_proceedings_fields(record, record.get("other_proceedings") or "Don't know"),
        ], intro="Other court cases which concern the children listed."),
        page("c100AttendingHearing", "Attending the hearing", [
            yesno("Will the applicant, or anyone else attending court, want to speak Welsh or read and write in Welsh during the proceedings?", ""),
            yesno("Do you know if an interpreter will be needed in the court to explain information in a certain language?", ""),
            yesno("Does the applicant, or anyone else attending the court, have a disability?", ""),
            yesno("Will the court need to make special arrangements for the applicant, or any child involved in the case?", ""),
            text("Give details of the special arrangements that are required.", special_arrangements_sentence(house_defaults("fl401").get("special_arrangements_details")), area=True, note="For example, a screen to separate the applicant from the respondent. The same sentence for every client: one box to copy."),
            yesno("Do you know if an intermediary will be required?", ""),
        ]),
        page("c100InternationalElement", "International element", [
            yesno("Do you have any reason to believe that any child, parent or potentially significant adult in the child's life may be habitually resident in another country abroad or in Scotland or Northern Ireland?", ""),
            yesno("Do you have any reason to believe that there may be an issue as to jurisdiction, relating to a country abroad or to Scotland or Northern Ireland, in this case?", ""),
            yesno("Has a request been made or should a request be made to a Central Authority or other competent authority in a foreign state or a consular authority in England and Wales?", ""),
        ]),
        page("c100LitigationCapacity", "Litigation capacity", [
            text("Give details of any factors affecting litigation capacity", "", area=True, optional=True),
            text("Provide details of any referral to or assessment by the Adult Learning Disability team, and/or any adult health service, where known, together with the outcome", "", area=True, optional=True),
            yesno("Are you aware of any other factors which may affect the ability of the person concerned to take part in the proceedings?", ""),
        ]),
        page("c100WelshLanguage", "Welsh language requirements", [
            yesno("Does any person in this case want orders or documents in Welsh?", ""),
        ]),
        page("c100ViewPdf", "View PDF application", [
            text("Open this file and save a copy (1)", "Draft_C100_application.pdf", optional=True, note="Click it in the portal, check it, and save it to the client's Preliminary Docs folder."),
            text("Open this file and save a copy (2)", "C1A_DocumentDraft.pdf", optional=True, note="The C1A draft: save it too."),
        ],
             intro="Do not skip this: save both draft PDF applications to the client's Preliminary Docs folder before you submit. Without them the firm has no copy of exactly what was filed."),
        page("c100Submit", "Submit and pay", [
            ticks("Confidentiality checks: ensure that no private information has been disclosed in the application.",
                  ["I have checked the application to ensure private information has not been disclosed."], []),
            ticks("Declaration: the legal representative signs the statement of truth for the applicant.", ["I agree with this statement"], [],
                  note="Only tick this when the legal representative is signing the form on behalf of the applicant."),
            yesno("Has the applicant applied for Help with Fees?", ""),
            radio("How is the fee paid? The application fee is £270.00.", ("Pay fee using Payment by Account (PBA)", "Pay by credit or debit card"), "Pay fee using Payment by Account (PBA)",
                  note="Select the firm's PBA from the dropdown in the portal. The account number is not kept here."),
            text("Enter a reference for your PBA account statements",
                 "-".join(x for x in (_t(record.get("company_reference")), _t(record.get("canonical_name"))) if x) if _t(record.get("company_reference")) else "",
                 note="Your own unique reference to identify the case: it appears on the PBA statement."),
        ]),
    ]


def other_proceedings_answer(text_: str) -> str:
    if not _t(text_):
        return ""
    return "Yes" if _PRIOR_PROCEEDINGS.search(text_) else "Don't know"


def _london_today_iso() -> str:
    from london_time import london_today

    return london_today().isoformat()


def _age(dob_iso: Any, today: dt.date | None = None) -> str:
    bits = _t(dob_iso).split("-")
    if len(bits) != 3 or not all(b.isdigit() for b in bits):
        return ""
    try:
        born = dt.date(int(bits[0]), int(bits[1]), int(bits[2]))
    except ValueError:
        return ""
    from london_time import london_today

    now = today or london_today()
    return str(now.year - born.year - ((now.month, now.day) < (born.month, born.day)))


def supporting_documents(record: dict[str, Any]) -> list[str]:
    surname = (_t(record.get("name_last")) or _t(record.get("canonical_name")).split(" ")[-1]).upper()
    if not surname:
        return []
    codes = [c for c in ("NMO", "OO", "PSO") if c in _orders(record)]
    return [f"Notice-of-Acting-{surname}.pdf", *(f"Draft-{c}-{surname}.docx" for c in codes)]


def _other_proceedings_fields(record: dict[str, Any], answer: str) -> list[dict[str, Any]]:
    if answer != "Yes":
        return []
    return [
        text("Other proceedings: name of the court (optional)", "", optional=True, note="From the earlier order. Add new once per earlier order or undertaking."),
        text("Other proceedings: case number (optional)", "", optional=True, note="From the earlier order."),
        text("Other proceedings: type of case", "", note="Required by the portal, e.g. FLA for a Family Law Act order or undertaking."),
        text("Other proceedings: any other details", "Undertaking" if record.get("undertaking") else "", note="Required by the portal."),
        text("Other proceedings: upload relevant order(s) (optional)", "", optional=True, note="Choose File and pick the earlier order or undertaking from the client's folder. It goes here and not in the supporting documents."),
    ]


def _known_address_fields(resp: dict[str, Any], addr: dict[str, str]) -> list[dict[str, Any]]:
    answer = "Yes" if addr["postcode"] or addr["building"] else ("No" if _t(resp.get("address_text")).lower() == "unknown" else "")
    question = yesno("Do you know their current address?", answer)
    if answer == "No":
        return [question]
    return [
        question,
        text("Enter a UK postcode", addr["postcode"]),
        select("Select an address", " ".join(x for x in (addr["building"], addr["town"]) if x)),
        text("Building and Street", addr["building"], optional=True), text("Address Line 2", addr["line2"], optional=True),
        text("Town or City", addr["town"], optional=True), text("Postcode/Zipcode", addr["postcode"], optional=True),
        text("Country", "United Kingdom", optional=True),
    ]


def _upload_page(record: dict[str, Any]) -> dict[str, Any]:
    names = supporting_documents(record)
    n = len(names)
    fields: list[dict[str, Any]] = [text("1. Upload witness statement (required)", "", note="Upload the signed witness statement as a Word or PDF file. Nothing to copy.")]
    fields += [
        text(f"2. Supporting document {i} of {n}", name, optional=True, note="Add new, Choose File, pick this file.")
        for i, name in enumerate(names, 1)
    ]
    warning = (f"Add exactly {n} supporting-document slots, one per file below, and no more: a slot cannot be removed once it is added, only changed. "
               "Check the file name before you press Choose File.")
    if _t(record.get("other_proceedings")) == "Yes":
        warning += " An earlier order or undertaking is not uploaded here: it goes in Other proceedings."
    return page("fl401UploadDocuments", "Upload documents", fields, intro=warning)


def _home_page(record: dict[str, Any], d: dict[str, Any], client_addr: dict[str, str], children: list[dict[str, Any]], c8: bool) -> dict[str, Any]:
    h = house_defaults("occupation_order")
    lives = ["The applicant", *(["The applicant\u2019s child or children"] if children else [])]
    ever = "Yes, the respondent" if _t(d.get("respondent_lives_with_applicant")) == "No" else ""
    note_addr = "C8: the applicant's address is withheld, so it is not shown here." if c8 else ""
    fields: list[dict[str, Any]] = [
        text("Enter a UK postcode", "" if c8 else client_addr["postcode"], note=note_addr),
        select("Select an address", "" if c8 else " ".join(x for x in (client_addr["building"], client_addr["town"]) if x)),
        text("Building and Street", "" if c8 else client_addr["building"], optional=True), text("Address Line 2", "" if c8 else client_addr["line2"], optional=True),
        text("Town or City", "" if c8 else client_addr["town"], optional=True), text("Postcode/Zipcode", "" if c8 else client_addr["postcode"], optional=True),
        text("Country", "United Kingdom", optional=True),
        ticks("Who currently lives at the above address (please select all that apply)?", HOME_LIVES, lives),
        radio("Has the applicant or the respondent ever lived at the above address but don\u2019t live there currently?", HOME_EVER_LIVED, ever),
        yesno("Do any children live at the above address that the applicant is responsible for?", "Yes" if children else ""),
    ]
    for i, child in enumerate(children, 1):
        name = _t(child.get("child_name")) or " ".join(x for x in (_t(child.get("name_first")), _t(child.get("name_last"))) if x)
        fields += [
            yesno(f"Child {i}: do you need to keep this information confidential?", "No"),
            text(f"Child {i}: child\u2019s full name", name), text(f"Child {i}: child\u2019s age", _age(child.get("dob_iso"))),
            yesno(f"Child {i}: is the respondent also responsible for the child?", "Yes" if _t(child.get("parental_responsibility")).upper() == "PR" else ""),
        ]
    fields += [
        yesno("Does the property have any features or adaptations that make it more accessible for the applicant, their children or anyone else living there?", h.get("property_adaptations", "")),
        yesno("Is there a mortgage on the property?", "", note="From the papers: not in the record."),
        radio("Is the property rented?", ("Yes", "No"), "", note="From the papers: not in the record."),
        yesno("Does the applicant have any home rights?", "", note="From the papers: not in the record."),
        ticks("What exactly does the applicant want to happen with their living situation?", HOME_WANTS, [w for w in HOME_WANTS if w in (h.get("wants") or [])]),
        ticks("Is there anything else the applicant wants to happen with their family home?", HOME_ELSE, [w for w in HOME_ELSE if w in (h.get("also_wants") or [])]),
        text("Is there anything else the applicant would want to be considered by the court?", "", area=True, optional=True),
    ]
    return page("fl401TheHome", "The home", fields, intro="Occupation order only.")


def fl401_pages(record: dict[str, Any]) -> list[dict[str, Any]]:
    client_first, client_last = _name(record.get("name_first"), record.get("name_last"), record.get("canonical_name"))
    resp = _party(record, "respondent")
    resp_first, resp_last = _name(resp.get("name_first"), resp.get("name_last"), resp.get("display_name"))
    client_addr = _addr(record)
    resp_addr = _addr(resp)
    c8 = bool(record.get("has_c8"))
    d = house_defaults("fl401")
    court = _t(record.get("court"))
    children = record.get("children") or []
    child_fields: list[dict[str, Any]] = [_any_children(record)]
    for i, child in enumerate(children, 1):
        name = _t(child.get("child_name")) or " ".join(x for x in (_t(child.get("name_first")), _t(child.get("name_last"))) if x)
        child_fields += [
            text(f"Child {i}: child's full name", name),
            date(f"Child {i}: child's date of birth", child.get("dob_iso")),
            text(f"Child {i}: applicant's relationship to child", "Mother" if _t(record.get("sex")).lower() == "female" else ("Father" if _t(record.get("sex")).lower() == "male" else "")),
            yesno(f"Child {i}: do the applicant and the respondent have shared parental responsibility?", "Yes" if _t(child.get("parental_responsibility")).upper() == "PR" else ""),
            text(f"Child {i}: respondent's relationship to child", "Father" if _t(resp.get("sex")).lower() == "male" else ("Mother" if _t(resp.get("sex")).lower() == "female" else "")),
        ]
    return [
        _court_page(record, "fl401", "solicitorCreate"),
        page("fl401TypeOfApplication", "Type of application", [
            ticks("Which order(s) are you applying for?", ["Non-molestation order", "Occupation order"],
                  [label for code, label in (("NMO", "Non-molestation order"), ("OO", "Occupation order")) if code in _orders(record)]),
            yesno("Is this linked to a C100 application?", "Yes" if "PSO" in _orders(record) else ("No" if _orders(record) else "")),
            text("Child Arrangements Case Number (FamilyMan cases not supported)", "", optional=True,
                 note="The C100's own 16-digit portal case number. A C100 and an FL401 each have their own number: never paste this application's number here."),
        ]),
        page("withoutNoticeOrderDetails", "Without notice order", [
            yesno("Do you want to apply for the order without giving notice to the respondent?", d.get("without_notice", "")),
            ticks("Why do you want to apply without giving notice to respondent? You can select more than one reason.", WITHOUT_NOTICE_REASONS, _reasons(d.get("without_notice_reasons")),
                  note="" if d.get("without_notice_reasons") else "Not in the record: tick from the witness statement."),
            text("Provide further details of why a without notice hearing is required.", d.get("without_notice_details", ""), area=True, optional=True),
            radio("Is the respondent subject to any bail conditions?", ("Yes", "No", "Don't know"), d.get("bail_conditions", "")),
            text("Is there anything else about the applicant's situation that you would like the court to be aware of, or know about or consider?", WITNESS_STATEMENT, area=True, optional=True),
        ]),
        page("applicantsDetails", "Applicant details", [
            text("First name(s)", client_first), text("Last name", client_last),
            text("Previous name (if any)", "", optional=True),
            date("Date of birth", record.get("dob_iso")),
            radio("Gender", GENDERS, _gender(record.get("sex"))),
            yesno("Does the applicant currently live in a refuge?", record.get("in_refuge", ""), note="Yes only when the signed statement says they are in one now; a planned move to one is No."),
            text("Enter a UK postcode", client_addr["postcode"], note="Press Find address, then pick the address from the Select an address dropdown."),
            select("Select an address", " ".join(x for x in (client_addr["building"], client_addr["town"]) if x)),
            text("Building and Street", client_addr["building"]), text("Address Line 2", client_addr["line2"], optional=True),
            text("Town or City", client_addr["town"], optional=True), text("Postcode/Zipcode", client_addr["postcode"], optional=True),
            text("Country", "United Kingdom", optional=True),
            yesno("Do you need to keep their address confidential?", "Yes" if c8 else "No", note="A C8 is generated by the portal when this is Yes."),
            *_applicant_contact_fields(record, confidential="Yes" if c8 else "No"),
            *_solicitor_fields(record),
        ], intro="Solicitor's details are at the foot of the page."),
        page("respondentsDetails", "Respondent details", [
            text("First name(s)", resp_first, optional=True), text("Last name", resp_last, optional=True),
            text("Previous name (if any)", "", optional=True),
            yesno("Is date of birth known?", "Yes" if _t(resp.get("dob_iso")) else ""),
            date("Date of birth", resp.get("dob_iso")),
            yesno("Does the respondent live with the applicant?", d.get("respondent_lives_with_applicant", "")),
            *_known_address_fields(resp, resp_addr),
            *_respondent_contact_fields(resp),
        ]),
        page("fl401Family", "Applicant's family", child_fields),
        page("respondentRelationship", "Relationship to respondent", _relationship_fields(record)),
        page("respondentBehaviour", "Respondent's behaviour", [
            ticks("What does the applicant want to stop the respondent from doing?", BEHAVIOUR_APPLICANT, list(BEHAVIOUR_APPLICANT), note="Every box: the client wants all of them."),
            ticks("What does the applicant want to stop the respondent from doing to their child or children (if applicable)?", BEHAVIOUR_CHILDREN, list(BEHAVIOUR_CHILDREN) if children else [],
                  note="" if children else "No children: leave every box blank."),
            text("Is there anything else the applicant wants the respondent to stop doing that is not mentioned in the questions above?", "Don't molest the applicant.", area=True),
        ]),
        *([_home_page(record, d, client_addr, children, c8)] if "OO" in _orders(record) else []),
        page("fl401OtherProceedings", "Other proceedings", [
            radio("Are there previous or ongoing family court proceedings involving the applicant and respondent?", ("Yes", "No", "Don't know"), record.get("other_proceedings") or d.get("other_proceedings", "Don't know"),
                  note="Yes only when the statement speaks of earlier orders or proceedings; otherwise Don't know."),
            *_other_proceedings_fields(record, record.get("other_proceedings") or d.get("other_proceedings", "Don't know")),
        ]),
        page("attendingTheHearing", "Attending the hearing", [
            yesno("Will the applicant, or anyone else attending court, want to speak Welsh or read and write in Welsh during the proceedings?", d.get("speak_welsh", "")),
            yesno("Do you know if an interpreter will be needed in the court to explain information in a certain language?", d.get("interpreter", "")),
            yesno("Does the applicant, or anyone else attending the court, have a disability?", d.get("disability", "")),
            yesno("Will the court need to make special arrangements for the applicant, or any child involved in the case?", d.get("special_arrangements", "")),
            *([text("Give details of the special arrangements that are required.", special_arrangements_sentence(d.get("special_arrangements_details")), area=True, note="The portal shows this as one text box. The same sentence for every client: one box to copy.")]
              if d.get("special_arrangements") != "No" else []),
            yesno("Do you know if an intermediary will be required?", d.get("intermediary", "")),
        ]),
        page("welshLanguageRequirements", "Welsh language requirements", [
            yesno("Does any person in this case want orders or documents in Welsh?", d.get("welsh_documents", "")),
        ]),
        _upload_page(record),
        page("fl401ViewPdf", "View PDF application", [
            text("Open this file and save a copy", "Draft_DA_application.pdf", optional=True, note="Click it in the portal, check it, and save it to the client's Preliminary Docs folder before you press Continue."),
        ], intro="Do not skip this: save the draft PDF application before you submit. Without it the firm has no copy of exactly what was filed."),
        page("fl401StatementOfTruth", "Statement of Truth and submit", [
            ticks("The applicant believes that the facts stated in this form and any continuation sheets are true. I am authorised by the applicant to sign this statement.",
                  ["I agree with this statement"], [], note="Tick only when signing for the applicant."),
            date("Date", _london_today_iso(), note="Today's date."),
            text("Your full name", _t(profile_sot("signer"))),
            text("Name of your firm", _t(profile_sot("firm"))),
            text("If signing on behalf of firm or company give position or office held", _t(profile_sot("position"))),
        ]),
    ]


def apply_entered(routes: list[dict[str, Any]], entered: dict[str, dict[str, Any]]) -> None:
    for route in routes:
        for pg in route["pages"]:
            answers = entered.get(pg["key"]) or {}
            for field in pg["fields"]:
                if field["label"] not in answers:
                    continue
                answer = answers[field["label"]]
                kind = field["kind"]
                if kind in ("text", "textarea", "select", "radio") and isinstance(answer, str):
                    field["value"] = _t(answer) if kind != "textarea" else answer.strip()
                    field["copy"] = bool(field["value"]) and kind in ("text", "textarea", "select")
                elif kind == "checkbox" and isinstance(answer, list):
                    field["values"] = [a for a in answer if a in field["options"]]
                elif kind == "date" and isinstance(answer, dict):
                    field["parts"] = {k: _t(answer.get(k)) for k in ("day", "month", "year")}
                    field["copy"] = any(field["parts"].values())
                else:
                    continue
                pg["entered"] = True


def stored_entered(matter_id: str) -> dict[str, dict[str, Any]]:
    import json

    try:
        from clientdb_sql import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT ref_value FROM matter_references WHERE matter_id = ? AND ref_type = ? ORDER BY updated_utc DESC", (_t(matter_id), "portal_entered"))
            row = cur.fetchone()
        data = json.loads(row[0]) if row and row[0] else {}
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def fill_linked_case_numbers(routes: list[dict[str, Any]], matter_id: str, saved: dict[str, str] | None = None) -> None:
    try:
        from vergil import portal_case_numbers

        held = saved if saved is not None else portal_case_numbers.get(matter_id)
        c100 = portal_case_numbers.digits(held.get("c100"))
    except Exception:
        return
    if not c100:
        return
    for route in routes:
        if route.get("id") != "fl401":
            continue
        for page_ in route.get("pages", []):
            for field in page_.get("fields", []):
                if field.get("kind") == "text" and _t(field.get("label")).startswith("Child Arrangements Case Number"):
                    field["value"] = c100
                    field["copy"] = True


_NAME_CACHE: dict[tuple[str, str], str] = {}


def _item_name(drive_id: str, item_id: str) -> str:
    key = (drive_id, item_id)
    if key not in _NAME_CACHE:
        try:
            import graph_files

            got = graph_files.graph_json(f"https://graph.microsoft.com/v1.0/drives/{drive_id}/items/{item_id}?$select=name", graph_files.token())
            _NAME_CACHE[key] = _t(got.get("name"))
        except Exception:
            return ""
    return _NAME_CACHE[key]


def signed_statement(matter_id: str) -> dict[str, str]:
    try:
        from onboarding.pipeline import milestones

        mid = _t(matter_id)
        link = milestones.marker_links([mid]).get(mid, "")
        if not link:
            return {}
        rows = milestones._ops_rows(
            "SELECT drive_id, item_id FROM matter_markers WHERE matter_id = ? AND marker = 'initial_ws_signed'", (mid,))
        name = _item_name(_t(rows[0][0]), _t(rows[0][1])) if rows else ""
        return {"link": link, "name": name or "Signed witness statement"}
    except Exception:
        return {}


def statement_text(matter_id: str) -> str:
    try:
        import subprocess

        import graph_files
        from onboarding.pipeline import milestones

        rows = milestones._ops_rows(
            "SELECT drive_id, item_id FROM matter_markers WHERE matter_id = ? AND marker = 'initial_ws_signed'", (_t(matter_id),))
        if not rows:
            return ""
        url = f"{graph_files.GRAPH}/drives/{_t(rows[0][0])}/items/{_t(rows[0][1])}/content"
        body = graph_files.graph_bytes(url, graph_files.token())
        if not body.startswith(b"%PDF"):
            body = graph_files.graph_bytes(url + "?format=pdf", graph_files.token())
        out = subprocess.run(["pdftotext", "-", "-"], input=body, capture_output=True, timeout=60, check=True)
        return out.stdout.decode("utf-8", "replace")
    except Exception:
        return ""


def refuge_answer(matter_id: str, statement: str | None = None) -> str:
    text_ = statement if statement is not None else statement_text(matter_id)
    if not text_:
        return ""
    from onboarding.pipeline import c8_form

    return "Yes" if c8_form.refuge_in_statement(text_) else "No"


def link_signed_statement(routes: list[dict[str, Any]], matter_id: str) -> None:
    found = signed_statement(matter_id)
    if not found:
        return
    for route in routes:
        for page_ in route.get("pages", []):
            for field in page_.get("fields", []):
                if _t(field.get("label")).startswith("1. Upload witness statement"):
                    field.update(value=found["name"], copy=True, link=found["link"],
                                 note="Choose File in the portal, then pick this one. The name is copied for the file picker.")


def build(matter_id: str, *, entered: dict[str, dict[str, Any]] | None = None, now: dt.datetime | None = None) -> dict[str, Any]:
    record = read_record(matter_id)
    when = (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    orders = _orders(record)
    routes = []
    if "PSO" in orders or "CAO" in orders or "COA" in orders or "SIO" in orders:
        routes.append({"id": "c100", "title": "C100 Child Arrangements", "tasks": [{"group": g, "items": list(i)} for g, i in C100_TASKS], "pages": c100_pages(record)})
    if "NMO" in orders or "OO" in orders:
        routes.append({"id": "fl401", "title": "FL401 Non-Molestation / Occupation", "pages": fl401_pages(record)})
    apply_entered(routes, entered if entered is not None else stored_entered(matter_id))
    fill_linked_case_numbers(routes, matter_id)
    link_signed_statement(routes, matter_id)
    return {
        "matter_id": _t(matter_id),
        "client_name": _t(record.get("canonical_name")),
        "court": _t(record.get("court")),
        "orders": sorted(orders),
        "contains_c8": bool(record.get("has_c8")),
        "generated_utc": when,
        "routes": routes,
    }
