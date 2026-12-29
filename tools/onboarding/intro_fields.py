from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

try:
    from onboarding import intro_children
except ImportError:
    import intro_children

try:
    from onboarding import intro_glossary
except ImportError:
    import intro_glossary

_DEFAULT_LABELS = (
    "ORDER REQUIRED", "FURTHER INFO", "NAME", "DOB", "ADDRESS", "NINO", "PHONE NO", "PHONE", "EMAIL", "BENEFITS",
    "CHILDREN", "WAGES", "MAINTENANCE", "CHILDCARE", "VEHICLE", "CAR", "BANK DETAILS", "PROPERTY",
    "VALUE /MORTG O/S", "RENT/MORTG PCM", "WORK ADDRESS", "BAIL CONDITIONS", "CHILDS ACC",
)
_DEFAULT_MARKERS = ("N/A", "NA", "NIL", "NONE", "NO", "UNKNOWN", "TBC")
_DEFAULT_NAME_NOTES = ("MAIDEN", "NEE", "NÉE", "AKA", "A.K.A", "FKA", "OTHER NAME", "OTHER NAMES", "ANY OTHER NAME", "ANY OTHER NAMES")


@lru_cache(maxsize=8)
def _label_regexes(labels: tuple[str, ...]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    alt = intro_glossary.phrase_regex(labels)
    return re.compile(rf"(?mi)^[ \t]*({alt})[ \t]*:[ \t]*"), re.compile(rf"(?i)(?<![A-Za-z/])({alt})\s*:\s*")


def _labels() -> tuple[str, ...]:
    return intro_glossary.abbreviations("label") or _DEFAULT_LABELS


@lru_cache(maxsize=8)
def _nil_regex(markers: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(rf"(?i)^\W*(?:{intro_glossary.phrase_regex(markers)}|n\s*/\s*a|-+|0)\W*$")


@lru_cache(maxsize=8)
def _name_tail_regex(notes: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(rf"(?i)\s*(?:\(.*|(?<![\w])(?:{intro_glossary.phrase_regex(notes)})(?![\w]).*)$")


_APPLICANT_RE = re.compile(r"(?i)DETAILS\s+OF\s+APPLICANT\s*:?")
_RESPONDENT_HEAD_RE = re.compile(r"(?im)^[ \t]*respondent[ \t]*(?:info|details)?[ \t]*:?[ \t]*$")
_END_RE = re.compile(r"(?im)^[ \t]*(?:kind\s+regards|regards|many\s+thanks|thanks|direct\s+line|direct\s+mobile|patron\s*:)")

_POSTCODE_RE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b", re.IGNORECASE)
_COUNTRY_TAIL_RE = re.compile(r"(?i)(?:[,\s]+(?:uk|u\.k\.|united\s+kingdom|england|great\s+britain|gb))+[\s.,]*$")
_BARE_NUMBER_RE = re.compile(r"\d+[A-Za-z]?(?:[-/]\d+[A-Za-z]?)?")
_NINO_RE = re.compile(r"\b([A-CEGHJ-PR-TW-Z]{2})\s*(\d{2})\s*(\d{2})\s*(\d{2})\s*([A-D])\b", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_TITLE_RE = re.compile(r"(?i)^(?:mr|mrs|ms|miss|mx|dr|master)\.?\s+")
_SAME_RE = re.compile(r"(?i)^\W*(?:same(?:\s+address)?|as\s+above|same\s+as\s+(?:client|applicant|above))\W*$")
_WITHHELD_RE = re.compile(r"(?i)^\W*(?:wh\b|withheld|c8\b|confidential)")


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace(" ", " ")).strip()


def labelled(text: str) -> list[tuple[str, int, int]]:
    line_re, inline_re = _label_regexes(_labels())
    found = [(re.sub(r"\s+", " ", m.group(1).upper()), m.start(), m.end()) for m in line_re.finditer(text)]
    if len(found) >= 3:
        return found
    return [(re.sub(r"\s+", " ", m.group(1).upper()), m.start(), m.end()) for m in inline_re.finditer(text)]


def blocks(text: str) -> tuple[str, str, list[str]]:
    notes: list[str] = []
    text = str(text or "")
    start = _APPLICANT_RE.search(text)
    body_start = start.end() if start else 0
    if not start:
        notes.append("no DETAILS OF APPLICANT heading")
    marks = [m for m in labelled(text[body_start:])]
    names = [m for m in marks if m[0] == "NAME"]
    head = _RESPONDENT_HEAD_RE.search(text, body_start)
    resp_start = -1
    if head and (not names or head.start() >= body_start + names[0][1]):
        resp_start = head.start()
    elif len(names) >= 2:
        resp_start = body_start + names[1][1]
    elif any(m[0] == "PHONE NO" for m in marks):
        resp_start = body_start + next(m[1] for m in marks if m[0] == "PHONE NO")
    if resp_start < 0:
        notes.append("no respondent block")
        end = _END_RE.search(text, body_start)
        return text[body_start : end.start() if end else len(text)], "", notes
    end = _END_RE.search(text, resp_start)
    return text[body_start:resp_start], text[resp_start : end.start() if end else len(text)], notes


def values(block: str) -> dict[str, str]:
    marks = labelled(block)
    out: dict[str, str] = {}
    for index, (label, _start, value_start) in enumerate(marks):
        stop = marks[index + 1][1] if index + 1 < len(marks) else len(block)
        out.setdefault(label, _clean(block[value_start:stop]))
    return out


def is_nil(value: str) -> bool:
    return not _clean(value) or bool(_nil_regex(intro_glossary.abbreviations("marker") or _DEFAULT_MARKERS).match(_clean(value)))


def parse_name(value: str) -> dict[str, str]:
    text = _clean(_name_tail_regex(intro_glossary.abbreviations("name-note") or _DEFAULT_NAME_NOTES).sub("", _clean(value)))
    text = _TITLE_RE.sub("", text)
    if is_nil(text):
        return {"full": "", "first": "", "middle": "", "last": ""}
    full = intro_children.display_name(text)
    words = full.split()
    if len(words) == 1:
        return {"full": full, "first": full, "middle": "", "last": ""}
    from sql.split_name_address_fields import SURNAME_PARTICLES

    last_at = len(words) - 1
    while last_at - 1 >= 1 and words[last_at - 1].lower() in SURNAME_PARTICLES:
        last_at -= 1
    return {"full": full, "first": words[0], "middle": " ".join(words[1:last_at]), "last": " ".join(words[last_at:])}


def parse_address(value: str) -> dict[str, Any]:
    raw = _clean(value)
    if is_nil(raw):
        return {"raw": raw, "kind": "none", "lines": [], "postcode": ""}
    if _SAME_RE.match(raw):
        return {"raw": raw, "kind": "same", "lines": [], "postcode": ""}
    kind = "withheld" if _WITHHELD_RE.match(raw) else "address"
    text = _COUNTRY_TAIL_RE.sub("", raw)
    matches = list(_POSTCODE_RE.finditer(text))
    postcode = ""
    if matches:
        last = matches[-1]
        postcode = f"{last.group(1).upper()} {last.group(2).upper()}"
        text = (text[: last.start()] + " " + text[last.end() :]).strip(" ,.")
    parts = [p.strip(" .") for p in text.split(",") if p.strip(" .")]
    parts = _dedupe(parts)
    for index in (0, 1):
        if index + 1 < len(parts) and _BARE_NUMBER_RE.fullmatch(parts[index]):
            parts[index : index + 2] = [f"{parts[index]} {parts[index + 1]}"]
    if len(parts) > 4:
        parts = parts[:3] + [", ".join(parts[3:])]
    return {"raw": raw, "kind": kind, "lines": parts, "postcode": postcode}


def _dedupe(parts: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for part in parts:
        key = re.sub(r"[^a-z0-9]", "", part.lower())
        if key and key not in seen:
            seen.add(key)
            out.append(part)
    return out


def address_text(parsed: dict[str, Any]) -> str:
    if parsed["kind"] in ("none", "same"):
        return parsed["raw"] if parsed["kind"] == "same" else ""
    return ", ".join([*parsed["lines"], parsed["postcode"]] if parsed["postcode"] else parsed["lines"])


def parse_phone(value: str) -> str:
    for chunk in re.split(r"[;/,]|\bor\b|\band\b", str(value or "")):
        digits = re.sub(r"[^\d+]", "", chunk)
        if len(re.sub(r"\D", "", digits)) >= 7:
            return digits
    return ""


def parse_email(value: str) -> str:
    match = _EMAIL_RE.search(str(value or ""))
    return match.group(0) if match else ""


def parse_nino(value: str) -> str:
    match = _NINO_RE.search(str(value or ""))
    return "".join(match.groups()).upper() if match else ""


def parse_dob(value: str) -> str:
    import field_shapes

    return field_shapes.parse_dob(_clean(value))


_OWNER_RE = re.compile(r"(?i)\bown(?:ed|er|s|ers)?\b|joint\s+names?|sole\s+names?|home\s*owner|\bmortg")
_TENANT_RE = re.compile(r"(?i)\brent(?:ed|s|ing|al)?\b|tenan(?:t|cy)|private\s+landlord|\bprs\b|landlord")
_SOCIAL_RE = re.compile(r"(?i)council|housing\s+assoc|\bh\.?a\.?\b|social\s+hous|registered\s+(?:provider|landlord)|\bla\b\s+propert")
_NO_MORTGAGE_RE = re.compile(
    r"(?i)\bno\s+mortg\w*|mortg\w*\s*[-]?\s*free|\bunencumbered\b|\bowned\s+outright\b|"
    r"\bmortg\w*\s*(?:o/?s|outstanding)?\s*[:=\-]?\s*(?:nil|none|no|0|£\s*0)\b"
)
_AMOUNT_RE = re.compile(r"£\s*(\d[\d,]*(?:\.\d+)?)\s*(k|m)?", re.IGNORECASE)


def _amount(text: str) -> float:
    match = _AMOUNT_RE.search(text)
    if not match:
        digits = re.search(r"\d[\d,]{2,}", text)
        return float(digits.group(0).replace(",", "")) if digits else 0.0
    number = float(match.group(1).replace(",", ""))
    return number * {"k": 1_000, "m": 1_000_000}.get((match.group(2) or "").lower(), 1)


def parse_property(prop: str, mortgage_field: str, rent_field: str) -> dict[str, str]:
    prop, mortg, rent = _clean(prop), _clean(mortgage_field), _clean(rent_field)
    notes: list[str] = []
    kinds = [name for name, pattern in (("owner", _OWNER_RE), ("tenant", _TENANT_RE), ("social", _SOCIAL_RE)) if pattern.search(prop)]
    tenure = kinds[0] if len(kinds) == 1 else ""
    if len(kinds) > 1:
        notes.append("tenure: PROPERTY reads as more than one kind")
    combined = f"{prop} / {mortg}"
    mortgage = ""
    if _NO_MORTGAGE_RE.search(combined):
        mortgage = "no"
    else:
        parts = [p.strip() for p in mortg.split("/")] if mortg else []
        outstanding = parts[1] if len(parts) > 1 else ""
        if outstanding and not is_nil(outstanding):
            mortgage = "yes" if _amount(outstanding) > 0 else ""
        elif len(parts) == 1 and re.search(r"(?i)mortg", mortg) and _amount(mortg) > 0:
            mortgage = "yes"
        if mortgage == "" and tenure in ("tenant", "social"):
            mortgage = ""
    if mortgage == "yes" and tenure in ("tenant", "social"):
        notes.append("mortgage: a mortgage amount on a rented or social home")
        mortgage = ""
    return {"tenure": tenure, "mortgage": mortgage, "notes": "; ".join(notes)}


def _party(vals: dict[str, str], *, applicant: bool) -> dict[str, Any]:
    name = parse_name(vals.get("NAME", ""))
    addr = parse_address(vals.get("ADDRESS", ""))
    out: dict[str, Any] = {
        "name_raw": vals.get("NAME", ""),
        "name": name,
        "dob_raw": vals.get("DOB", ""),
        "dob_iso": parse_dob(vals.get("DOB", "")),
        "address_raw": vals.get("ADDRESS", ""),
        "address": addr,
        "phone": parse_phone(vals.get("PHONE", "") or vals.get("PHONE NO", "")),
        "phone_raw": vals.get("PHONE", "") or vals.get("PHONE NO", ""),
        "work_address": parse_address(vals.get("WORK ADDRESS", "")),
    }
    if applicant:
        children_field = vals.get("CHILDREN", "")
        out.update(
            email=parse_email(vals.get("EMAIL", "")),
            nino=parse_nino(vals.get("NINO", "")),
            order_required=vals.get("ORDER REQUIRED", ""),
            benefits=vals.get("BENEFITS", ""),
            children_field=children_field,
            children=intro_children.parse(children_field) if children_field and not is_nil(children_field) else [],
            property_raw=vals.get("PROPERTY", ""),
            mortgage_raw=vals.get("VALUE /MORTG O/S", ""),
            rent_raw=vals.get("RENT/MORTG PCM", ""),
            **{f"home_{k}": v for k, v in parse_property(vals.get("PROPERTY", ""), vals.get("VALUE /MORTG O/S", ""), vals.get("RENT/MORTG PCM", "")).items()},
        )
    return out


def parse(text: str) -> dict[str, Any]:
    applicant_block, respondent_block, notes = blocks(text)
    result = {
        "applicant": _party(values(applicant_block), applicant=True),
        "respondent": _party(values(respondent_block), applicant=False) if respondent_block else {},
        "notes": notes,
    }
    if not result["applicant"]["name"]["full"]:
        result["notes"].append("no applicant NAME")
    return result


def legacy_fields(text: str) -> dict[str, str]:
    parsed = parse(text)
    app, resp = parsed["applicant"], parsed["respondent"]
    if not app["name"]["full"] and not app["address"]["lines"]:
        return {}
    out = {
        "client_name": app["name"]["full"],
        "client_dob": app["dob_raw"] if app["dob_iso"] else "",
        "client_address": address_text(app["address"]),
        "client_nino": app["nino"],
        "client_phone": app["phone"],
        "client_email": app["email"],
        "order_type": app["order_required"],
    }
    if resp:
        out.update(
            respondent_name=resp["name"]["full"],
            respondent_dob=resp["dob_raw"] if resp["dob_iso"] else "",
            respondent_phone=resp["phone"],
            respondent_address=address_text(resp["address"]),
        )
    return {k: v for k, v in out.items() if v}
