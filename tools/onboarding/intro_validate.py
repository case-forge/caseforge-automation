from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

TOOLS_DIR = Path(__file__).resolve().parent.parent
for _path in (TOOLS_DIR, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from london_time import london_today

try:
    from onboarding import intro_children, intro_fields, intro_glossary
except ImportError:
    import intro_children
    import intro_fields
    import intro_glossary

Result = tuple[bool, list[str]]


def marker_words() -> frozenset[str]:
    return MARKER_WORDS | {a.lower() for a in intro_glossary.abbreviations("marker")}

MARKER_WORDS = frozenset({
    "pr", "p.r", "na", "n/a", "tbc", "unknown", "none", "nil", "no", "yes", "twin", "twins", "triplets", "son", "daughter",
    "child", "children", "both", "mother", "father", "mum", "dad", "ex", "partner", "applicant", "respondent",
})
_TITLES = frozenset({"mr", "mrs", "ms", "miss", "mx", "dr", "master"})
_POSTCODE_FULL = re.compile(r"[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}", re.IGNORECASE)
_BARE_NUMBER = re.compile(r"\d+[A-Za-z]?(?:[-/]\d+[A-Za-z]?)?")
_NOISE_TOKENS = frozenset({"uk", "united", "kingdom", "england", "gb", "britain", "great"})


def _tokens(text: Any) -> list[str]:
    return re.findall(r"[a-z0-9]+", str(text or "").lower())


def _postcode_tokens(text: Any) -> set[str]:
    return {tok for match in _POSTCODE_FULL.finditer(str(text or "")) for tok in _tokens(match.group(0))}




def validate_address(source: str, lines: Iterable[str], postcode: str, *, kind: str = "address") -> Result:
    lines = [str(x) for x in lines if str(x or "").strip()]
    reasons: list[str] = []
    if kind in ("none", "same"):
        return (not lines, [] if not lines else ["address.invented"])
    if kind == "withheld":
        return True, []
    source_postcodes = [re.sub(r"\s+", "", m.group(0)).upper() for m in _POSTCODE_FULL.finditer(str(source or ""))]
    source_words = _POSTCODE_FULL.sub(" ", str(source or ""))
    source_tokens = [t for t in _tokens(source_words) if t not in _NOISE_TOKENS]
    given = set(_tokens(" ".join(lines)))
    lost = [t for t in source_tokens if t not in given]
    if source_tokens and lost:
        reasons.append("address.part_lost")
    read_postcode = re.sub(r"\s+", "", str(postcode or "")).upper()
    if not source_postcodes:
        reasons.append("gap.postcode_missing")
    elif not read_postcode:
        reasons.append("address.postcode_missing")
    elif not _POSTCODE_FULL.fullmatch(str(postcode).strip()):
        reasons.append("address.postcode_invalid")
    elif read_postcode != source_postcodes[-1]:
        reasons.append("address.postcode_changed")
    if len(lines) > 1 and _BARE_NUMBER.fullmatch(lines[0].strip()):
        reasons.append("address.number_alone")
    if not lines:
        reasons.append("address.no_lines")
    if len(lines) > 4:
        reasons.append("address.too_many_lines")
    return _verdict(reasons)


def _verdict(reasons: list[str]) -> Result:
    return not [r for r in reasons if not r.startswith("gap.")], reasons


def validate_name(source: str, first: str, middle: str, last: str, *, whole_required: bool = True) -> Result:
    reasons: list[str] = []
    parts = [str(x or "").strip() for x in (first, middle, last)]
    given = set(_tokens(" ".join(parts)))
    for token in given:
        if token in marker_words():
            reasons.append("name.marker_word")
            break
    if any(parts[0:1]) and not parts[2]:
        reasons.append("name.no_surname")
    src = re.sub(r"(?i)\s*(?:\(.*|\b(?:maiden|nee|aka|fka|other\s+names?|any\s+other\s+names?)\b.*)$", "", str(source or ""))
    words = [t for t in _tokens(src) if t not in _TITLES]
    if whole_required and words and not any(parts):
        reasons.append("name.empty")
    elif words and any(parts) and any(t not in given for t in words):
        reasons.append("name.word_lost")
    return _verdict(reasons)


def validate_children(field_text: str, rows: Iterable[dict[str, Any]], *, today: dt.date | None = None) -> Result:
    today = today or london_today()
    rows = [dict(r) for r in rows]
    reasons: list[str] = []
    dates = len(list(intro_children._DATE_RE.finditer(str(field_text or ""))))
    named = [r for r in rows if str(r.get("name") or r.get("child_name") or "").strip()]
    if dates and len(named) < dates:
        reasons.append("children.count_mismatch")
    elif dates and len(named) > dates:
        reasons.append("gap.children_more_than_dates")
    seen: set[tuple[str, str]] = set()
    for row in named:
        name = str(row.get("name") or row.get("child_name") or "")
        if any(t in marker_words() for t in _tokens(name)):
            reasons.append("children.marker_as_name")
        dob = str(row.get("dob") or row.get("dob_iso") or "")
        if dob:
            try:
                born = dt.date.fromisoformat(dob)
            except ValueError:
                reasons.append("children.bad_dob")
            else:
                if born > today or (today.year - born.year - ((today.month, today.day) < (born.month, born.day))) >= 18:
                    reasons.append("gap.child_not_under_18")
        key = (intro_children.compact(name), dob)
        if key in seen:
            reasons.append("children.duplicate")
        seen.add(key)
    return _verdict(sorted(set(reasons)))


def validate_phone(value: str, *, required: bool = False) -> Result:
    digits = re.sub(r"\D", "", str(value or ""))
    if not digits:
        return (not required), ([] if not required else ["phone.missing"])
    if digits.startswith("44"):
        digits = "0" + digits[2:]
    if len(digits) in (10, 11) and digits.startswith("0"):
        return True, []
    return True, ["gap.phone_shape"]


def validate_email(value: str, *, required: bool = False) -> Result:
    text = str(value or "").strip()
    if not text:
        return (not required), ([] if not required else ["email.missing"])
    return bool(re.fullmatch(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", text)), ([] if re.fullmatch(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", text) else ["email.shape"])


def validate_dob(iso: str, *, today: dt.date | None = None) -> Result:
    today = today or london_today()
    if not str(iso or "").strip():
        return True, []
    try:
        born = dt.date.fromisoformat(str(iso))
    except ValueError:
        return False, ["dob.invalid"]
    age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    return (16 <= age <= 110), ([] if 16 <= age <= 110 else ["dob.implausible"])


def validate_home(source_property: str, source_mortgage: str, tenure: str, mortgage: str) -> Result:
    reasons: list[str] = []
    said_no = bool(intro_fields._NO_MORTGAGE_RE.search(f"{source_property} / {source_mortgage}"))
    if said_no and mortgage == "yes":
        reasons.append("home.mortgage_contradicts_intro")
    if mortgage == "no" and not said_no:
        reasons.append("home.mortgage_no_not_stated")
    kinds = [n for n, p in (("owner", intro_fields._OWNER_RE), ("tenant", intro_fields._TENANT_RE), ("social", intro_fields._SOCIAL_RE)) if p.search(str(source_property or ""))]
    if tenure and kinds and tenure not in kinds:
        reasons.append("home.tenure_contradicts_intro")
    if tenure in ("tenant", "social") and mortgage == "yes":
        reasons.append("home.mortgage_on_rented")
    return _verdict(reasons)


def validate_cross(applicant: dict[str, Any], respondent: dict[str, Any]) -> Result:
    reasons: list[str] = []
    a_name, r_name = _tokens(applicant.get("name")), _tokens(respondent.get("name"))
    if a_name and a_name == r_name:
        reasons.append("cross.same_person")
    if applicant.get("dob_iso") and applicant.get("dob_iso") == respondent.get("dob_iso"):
        reasons.append("cross.same_dob")
    a_addr, r_addr = _tokens(applicant.get("address")), _tokens(respondent.get("address"))
    if a_addr and a_addr == r_addr and respondent.get("address_kind") != "same":
        reasons.append("cross.same_address")
    return _verdict(reasons)




def record_from_intro(parsed: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for role in ("applicant", "respondent"):
        party = parsed.get(role) or {}
        if not party:
            continue
        name = party["name"]
        out[role] = {
            "first": name["first"], "middle": name["middle"], "last": name["last"], "name": name["full"],
            "dob_iso": party["dob_iso"], "address_kind": party["address"]["kind"],
            "lines": party["address"]["lines"], "postcode": party["address"]["postcode"],
            "phone": party["phone"], "email": party.get("email", ""),
        }
        if role == "applicant":
            out[role].update(children=party["children"], tenure=party["home_tenure"], mortgage=party["home_mortgage"])
    return out


def check_party(source: dict[str, Any], record: dict[str, Any], *, applicant: bool, skip: Iterable[str] = ()) -> dict[str, Result]:
    out: dict[str, Result] = {}
    out["address"] = (True, []) if "address" in skip else validate_address(source["address_raw"], record.get("lines") or [], record.get("postcode") or "", kind=source["address"]["kind"])
    out["name"] = validate_name(source["name_raw"], record.get("first", ""), record.get("middle", ""), record.get("last", ""))
    out["dob"] = validate_dob(record.get("dob_iso", ""))
    out["phone"] = validate_phone(record.get("phone", ""))
    if applicant:
        out["email"] = validate_email(record.get("email", ""))
        out["children"] = validate_children(source.get("children_field", ""), record.get("children") or [])
        if source.get("property_raw") or source.get("mortgage_raw"):
            out["home"] = validate_home(source.get("property_raw", ""), source.get("mortgage_raw", ""), record.get("tenure", ""), record.get("mortgage", ""))
    return out


_SENTENCES = {
    "address.part_lost": "A part of the {who}'s address was lost: check the address against the intro.",
    "address.postcode_missing": "The {who}'s address has no postcode: find it, never guess.",
    "address.postcode_invalid": "The {who}'s postcode is not a valid UK postcode.",
    "gap.postcode_missing": "The {who}'s address has no postcode on the intro: find it, never guess.",
    "gap.phone_shape": "The {who}'s phone number is not a normal UK length: check it.",
    "gap.children_more_than_dates": "The intro's CHILDREN line has fewer dates of birth than children: check them.",
    "gap.child_not_under_18": "A child listed on the intro is 18 or over: check the children.",
    "address.postcode_changed": "The {who}'s postcode differs from the intro's.",
    "address.number_alone": "The {who}'s house number sits on a line by itself: check the address lines.",
    "name.word_lost": "A word of the {who}'s name was left out: check the name against the intro.",
    "name.marker_word": "The {who}'s name contains a marker (PR, N/A, TBC): check it.",
    "name.no_surname": "The {who} has no surname recorded.",
    "children.count_mismatch": "The children read do not match the dates on the intro's CHILDREN line: check them.",
    "children.marker_as_name": "A child's name is a marker word (such as PR): check the children.",
    "children.not_under_18": "A child listed is not under 18: check the date of birth.",
    "children.duplicate": "A child is listed twice.",
    "home.mortgage_contradicts_intro": "The intro says there is no mortgage but one was read.",
    "home.tenure_contradicts_intro": "The home's tenure read does not match the intro's PROPERTY line.",
    "cross.same_person": "The applicant and respondent read as the same person.",
    "cross.same_dob": "The applicant and respondent have the same date of birth.",
}


def review_reasons(results: dict[str, dict[str, Result]]) -> list[str]:
    out: list[str] = []
    for role in ("applicant", "respondent", "cross"):
        for _field, (ok, reasons) in (results.get(role) or {}).items():
            if ok:
                continue
            for code in [r for r in reasons if not r.startswith("gap.")]:
                text = _SENTENCES.get(code)
                if text:
                    out.append(text.format(who=role if role != "cross" else "party"))
        for _field, (_ok, reasons) in (results.get(role) or {}).items():
            for code in reasons:
                if code.startswith("gap.") and _SENTENCES.get(code):
                    out.append(_SENTENCES[code].format(who=role if role != "cross" else "party"))
    return sorted(set(out))


def review_reasons_for_text(text: str, fields: dict[str, Any] | None = None) -> list[str]:
    try:
        parsed = intro_fields.parse(text)
        record = record_from_intro(parsed)
        if fields:
            record = merge_flat(record, fields)
        results: dict[str, dict[str, Result]] = {}
        for role in ("applicant", "respondent"):
            if parsed.get(role) and record.get(role):
                results[role] = check_party(parsed[role], record[role], applicant=role == "applicant")
        if parsed.get("respondent") and record.get("respondent"):
            results["cross"] = {"parties": validate_cross({**record["applicant"], "name": record["applicant"]["name"], "address": " ".join(record["applicant"]["lines"]), "address_kind": "address"}, {**record["respondent"], "address": " ".join(record["respondent"]["lines"])})}
        return review_reasons(results)
    except Exception:
        return []


def merge_flat(record: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    from sql.split_name_address_fields import classify_address, classify_name

    out = {role: dict(party) for role, party in record.items()}
    for role, prefix in (("applicant", "client"), ("respondent", "respondent")):
        party = out.get(role)
        if party is None:
            continue
        name = str(fields.get(f"{prefix}_name") or "").strip()
        if name:
            split = classify_name(name) or ("", "", "")
            party.update(first=split[0] or name, middle=split[1], last=split[2], name=name)
        addr = str(fields.get(f"{prefix}_address") or "").strip()
        if addr:
            split_addr = classify_address(addr) or {}
            party["lines"] = [split_addr.get(f"address_line{i}", "") for i in range(1, 5) if split_addr.get(f"address_line{i}")] or [addr]
            party["postcode"] = split_addr.get("address_postcode", "")
        dob = fields.get(f"{prefix}_dob")
        if dob:
            party["dob_iso"] = intro_fields.parse_dob(str(dob))
    return out




def mask_address(raw: str) -> str:
    text = intro_fields._COUNTRY_TAIL_RE.sub("", str(raw or "")).strip()
    text = _POSTCODE_FULL.sub("<POSTCODE>", text)
    out = []
    for part in [p.strip() for p in text.split(",") if p.strip()]:
        if part == "<POSTCODE>":
            out.append(part)
        elif _BARE_NUMBER.fullmatch(part):
            out.append("<NUM>")
        elif part[:1].isdigit():
            out.append("<NUM> <WORDS>")
        elif "<POSTCODE>" in part:
            out.append("<WORDS> <POSTCODE>")
        elif re.match(r"(?i)(flat|apartment|apt|unit|room)\b", part):
            out.append("<FLAT>")
        else:
            out.append("<WORDS>")
    return ", ".join(out) or "<EMPTY>"


def mask_lines(lines: Iterable[str], postcode: str) -> str:
    out = []
    for part in lines:
        part = str(part).strip()
        out.append("<NUM>" if _BARE_NUMBER.fullmatch(part) else "<NUM> <WORDS>" if part[:1].isdigit() else "<WORDS>")
    if postcode:
        out.append("<POSTCODE>")
    return " | ".join(out) or "<EMPTY>"


def mask_name(raw: str) -> str:
    words = [w for w in re.split(r"\s+", str(raw or "").strip()) if w]
    return "<NAME:" + str(len(words)) + ">" if words else "<EMPTY>"


def mask_children(raw: str) -> str:
    text = str(raw or "")
    text = intro_children._DATE_RE.sub(lambda m: " D " if re.search(r"\d\s*[./\-]\s*\d", m.group(0)) else " MY ", text)
    text = re.sub(r"\b\d{1,2}\s*(?:yrs?|years?|y/?o)\b", " AGE ", text, flags=re.IGNORECASE)
    keep = "PR|D|MY|AGE|TWINS?|TRIPLETS?|SON|DAUGHTER|BOY|GIRL|MALE|FEMALE|M|F|YES|NO|BOTH|AND"
    text = re.sub(rf"\b(?!(?:{keep})\b)[A-Za-z][A-Za-z'\-]*\b", "N", text)
    text = re.sub(r"\b\d+\b", "#", text)
    return re.sub(r"\s+", " ", text).strip()[:90]


def mask_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    return f"<{len(digits)} digits, starts {'0' if digits.startswith('0') else '44' if digits.startswith('44') else 'other'}>"


def _lost_classes(source: str, lines: Iterable[str], postcode: str) -> str:
    given = set(_tokens(" ".join(lines) + " " + str(postcode or "")))
    lost = [t for t in _tokens(source) if t not in given and t not in _NOISE_TOKENS]
    parts = len([p for p in _POSTCODE_FULL.sub("", str(source or "")).split(",") if p.strip(" .")])
    return f"source {parts} parts, read {len([x for x in lines if x])} lines; lost " + ", ".join("NUM" if t.isdigit() else "NUMWORD" if re.search(r"\d", t) else "WORD" for t in lost[:4])




def _legacy_module() -> Any:
    path = next(Path(__file__).resolve().parent.glob("*-intake-check.py"))
    spec = importlib.util.spec_from_file_location("intake_check_for_validate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def old_record(text: str, legacy: Any, parsed: dict[str, Any]) -> dict[str, Any]:
    saved, intro_fields.legacy_fields = intro_fields.legacy_fields, lambda _text: {}
    try:
        fields = legacy._extract_fields_regex(text)
    finally:
        intro_fields.legacy_fields = saved
    base = record_from_intro({"applicant": {**parsed["applicant"], "name": {"first": "", "middle": "", "last": "", "full": ""}, "address": {"kind": "none", "lines": [], "postcode": ""}, "dob_iso": "", "phone": "", "email": "", "children": [], "home_tenure": "", "home_mortgage": ""},
                              "respondent": ({**parsed["respondent"], "name": {"first": "", "middle": "", "last": "", "full": ""}, "address": {"kind": "none", "lines": [], "postcode": ""}, "dob_iso": "", "phone": ""} if parsed.get("respondent") else {})})
    out = merge_flat(base, fields)
    for role, prefix in (("applicant", "client"), ("respondent", "respondent")):
        if role in out:
            out[role]["phone"] = re.sub(r"[^\d+]", "", str(fields.get(f"{prefix}_phone") or ""))
            out[role]["email"] = str(fields.get(f"{prefix}_email") or "")
    if "applicant" in out:
        old_children = intro_children.parse(text)
        out["applicant"]["children"] = old_children
    return out


def select_intros(conn: Any, n: int, days: int, live_root: str) -> list[str]:
    rows = conn.execute(
        "SELECT path FROM onedrive_items WHERE item_type='file' AND deleted_at_utc IS NULL AND name LIKE 'intro.%.pdf' "
        "AND path LIKE ? AND modified_utc > date('now', ?) ORDER BY modified_utc DESC",
        (f"%{live_root}/%", f"-{int(days)} day"),
    ).fetchall()
    paths = [r[0] for r in rows]
    if len(paths) <= n:
        return paths
    step = len(paths) / n
    return [paths[int(i * step)] for i in range(n)]


def stored_for(path: str, roots: list[tuple[str, str]], clientdb: Any) -> dict[str, Any] | None:
    matter = next((m for m, root in roots if path.startswith(root.rstrip("/") + "/")), None)
    if matter is None:
        return None
    cur = clientdb.cursor()
    cur.execute(
        "SELECT role, name_first, name_middle, name_last, display_name, dob_iso, address_line1, address_line2, address_line3, address_line4, "
        "address_postcode, phone_primary, email_primary, address_text FROM matter_parties WHERE matter_id = ?", (matter,))
    out: dict[str, Any] = {"matter_id": matter}
    from sql.split_name_address_fields import classify_address, classify_name

    party_rows = cur.fetchall()
    cur.execute("SELECT has_c8 FROM matters WHERE matter_id = ?", (matter,))
    c8_row = cur.fetchone()
    out["has_c8"] = bool(c8_row and c8_row[0])

    for row in party_rows:
        role = "respondent" if "respond" in str(row[0] or "").lower() else "applicant" if re.search(r"applic|client", str(row[0] or ""), re.I) else ""
        if not role or role in out:
            continue
        first, middle, last, display = row[1] or "", row[2] or "", row[3] or "", row[4] or ""
        if not (first or last) and display:
            first, middle, last = classify_name(str(display)) or (str(display), "", "")
        lines, postcode = [x for x in row[6:10] if x], row[10] or ""
        if not lines and row[13]:
            split = classify_address(str(row[13])) or {}
            lines = [split.get(f"address_line{i}", "") for i in range(1, 5) if split.get(f"address_line{i}")] or [str(row[13])]
            postcode = postcode or split.get("address_postcode", "")
        out[role] = {
            "first": first, "middle": middle, "last": last, "name": display, "dob_iso": str(row[5] or ""),
            "lines": lines, "postcode": postcode, "phone": re.sub(r"[^\d+]", "", str(row[11] or "")), "email": row[12] or "",
        }
    cur.execute("SELECT child_name, dob_iso FROM matter_children WHERE matter_id = ? AND LOWER(COALESCE(child_name, '')) NOT LIKE 'unnamed child%'", (matter,))
    if "applicant" in out:
        out["applicant"]["children"] = [{"name": r[0], "dob": str(r[1] or "")} for r in cur.fetchall()]
    return out


def measure(n: int, days: int) -> dict[str, Any]:
    import sqlite3

    import clientdb_sql
    import ops_db
    from onboarding.pipeline import court_common as cc
    from pypdf import PdfReader
    import io

    legacy = _legacy_module()
    from onboarding.pipeline import LIVE_BASE

    live_root = LIVE_BASE.rsplit("/", 1)[-1]
    conn = sqlite3.connect(str(ops_db.resolve_ops_db_path(None)))
    roots = [(str(m), p) for m, p in conn.execute("SELECT matter_id, folder_path FROM matter_onedrive_roots WHERE folder_path <> ''")]
    paths = select_intros(conn, n, days, live_root)
    rates: dict[str, dict[str, list[int]]] = {"old": defaultdict(lambda: [0, 0]), "new": defaultdict(lambda: [0, 0]), "stored": defaultdict(lambda: [0, 0])}
    classes: dict[str, dict[str, Any]] = {}
    disagree: Counter[str] = Counter()
    disagree_examples: dict[str, str] = {}
    unreadable = no_layout = matched = 0
    with clientdb_sql.get_connection() as db:
        for path in paths:
            try:
                text = "\n".join((pg.extract_text() or "") for pg in PdfReader(io.BytesIO(cc.download(path))).pages)
            except Exception:
                unreadable += 1
                continue
            parsed = intro_fields.parse(text)
            if not parsed["applicant"]["name"]["full"] and not parsed["applicant"]["address"]["lines"]:
                no_layout += 1
                continue
            readings = {"new": record_from_intro(parsed), "old": old_record(text, legacy, parsed)}
            stored = stored_for(path, roots, db)
            if stored:
                matched += 1
                readings["stored"] = {k: v for k, v in stored.items() if k in ("applicant", "respondent")}
            for label, record in readings.items():
                for role in ("applicant", "respondent"):
                    if not parsed.get(role) or role not in record:
                        continue
                    skip = ("address",) if label == "stored" and role == "applicant" and (stored or {}).get("has_c8") else ()
                    for field, (ok, reasons) in check_party(parsed[role], record[role], applicant=role == "applicant", skip=skip).items():
                        cell = rates[label][f"{role}.{field}"]
                        cell[0] += 1
                        cell[1] += 1 if ok else 0
                        for code in reasons:
                            entry = classes.setdefault(f"{label}:{code}", {"count": 0, "example": ""})
                            entry["count"] += 1
                            if not entry["example"]:
                                entry["example"] = _example(code, parsed[role], record[role])
            if "stored" in readings:
                for role in ("applicant", "respondent"):
                    new_party, old_party = readings["new"].get(role), readings["stored"].get(role)
                    if not new_party or not old_party:
                        continue
                    for field, differs in _differences(new_party, old_party).items():
                        if differs:
                            disagree[f"{role}.{field}"] += 1
                            disagree_examples.setdefault(f"{role}.{field}", _disagreement_example(field, new_party, old_party))
    return {"sample": len(paths), "unreadable": unreadable, "no_intro_layout": no_layout, "matched_to_a_stored_matter": matched,
            "rates": {k: {f: tuple(v) for f, v in sorted(cells.items())} for k, cells in rates.items()},
            "classes": classes, "disagreements": dict(disagree), "disagreement_examples": disagree_examples}


def _differences(new: dict[str, Any], stored: dict[str, Any]) -> dict[str, bool]:
    norm_lines = lambda r: sorted(_tokens(" ".join(r.get("lines") or []) + " " + str(r.get("postcode") or "")))
    return {
        "address": bool(new.get("lines")) and norm_lines(new) != norm_lines(stored),
        "name": bool(new.get("last") or new.get("first")) and _tokens(f"{new.get('first')} {new.get('last')}") != _tokens(f"{stored.get('first')} {stored.get('last')}"),
        "dob": bool(new.get("dob_iso")) and new.get("dob_iso") != stored.get("dob_iso"),
        "phone": bool(new.get("phone")) and re.sub(r"\D", "", new["phone"])[-10:] != re.sub(r"\D", "", stored.get("phone", ""))[-10:],
        "children": "children" in new and sorted((intro_children.compact(c.get("name")), str(c.get("dob") or "")) for c in new.get("children") or [])
        != sorted((intro_children.compact(c.get("name")), str(c.get("dob") or "")) for c in stored.get("children") or []),
    }


def _example(code: str, source: dict[str, Any], record: dict[str, Any]) -> str:
    if code.startswith("address"):
        extra = f" ({_lost_classes(source['address_raw'], record.get('lines') or [], record.get('postcode') or '')})" if code == "address.part_lost" else ""
        return f"source {mask_address(source['address_raw'])}  ->  read {mask_lines(record.get('lines') or [], record.get('postcode') or '')}{extra}"
    if code.startswith("phone"):
        return f"source {mask_phone(source.get('phone_raw', ''))}  ->  read {mask_phone(record.get('phone', ''))}"
    if code.startswith("name"):
        return f"source {mask_name(source['name_raw'])}  ->  read {mask_name(record.get('name') or ' '.join(filter(None, (record.get('first'), record.get('middle'), record.get('last')))))}"
    if code.startswith("children"):
        return f"source {mask_children(source.get('children_field', ''))}  ->  {len(record.get('children') or [])} rows"
    return "(no example)"


def _disagreement_example(field: str, new: dict[str, Any], stored: dict[str, Any]) -> str:
    if field == "address":
        return f"new {mask_lines(new.get('lines') or [], new.get('postcode') or '')}  vs stored {mask_lines(stored.get('lines') or [], stored.get('postcode') or '')}"
    if field == "children":
        return f"new {len(new.get('children') or [])} rows  vs stored {len(stored.get('children') or [])} rows"
    return "differs"


def format_report(result: dict[str, Any]) -> str:
    lines = [f"sample {result['sample']} intros; unreadable {result['unreadable']}; no intro layout {result['no_intro_layout']}; "
             f"matched to a stored matter {result['matched_to_a_stored_matter']}", ""]
    fields = sorted({f for cells in result["rates"].values() for f in cells})
    lines.append(f"{'field':24s}" + "".join(f"{label:>16s}" for label in ("old", "new", "stored")))
    for field in fields:
        row = f"{field:24s}"
        for label in ("old", "new", "stored"):
            checked, ok = result["rates"][label].get(field, (0, 0))
            row += f"{(str(ok) + '/' + str(checked) + ' ' + format(100 * ok / checked, '.0f') + '%') if checked else '-':>16s}"
        lines.append(row)
    lines += ["", "failure classes (count; one masked example):"]
    for code, entry in sorted(result["classes"].items(), key=lambda kv: -kv[1]["count"]):
        lines.append(f"  {entry['count']:4d}  {code:42s} {entry['example']}")
    lines += ["", "new reading vs the stored record (counts):"]
    for field, count in sorted(result["disagreements"].items(), key=lambda kv: -kv[1]):
        lines.append(f"  {count:4d}  {field:24s} {result['disagreement_examples'].get(field, '')}")
    lines.append("\nnot measured: the model path (the intake asks a model first and uses these readings to fill gaps).")
    return "\n".join(lines)



RESTORE_NOTE = "postcode restored from the intro"
LOOKUP_NOTE = "postcode found by lookup"
CHANGED_BY = "Postcode backfill"
OWNER_APPROVED_FLAG = "--owner-approved"


def _address_words(value: Any) -> set[str]:
    return {t for t in _tokens(_POSTCODE_FULL.sub(" ", str(value or ""))) if t not in _NOISE_TOKENS}


def classify_gap(role: str, stored_text: str, intro_address: dict[str, Any] | None, *, lookup_live: bool = False,
                 lookup_fn: Any = None) -> dict[str, str]:
    stored = " ".join(str(stored_text or "").split())
    out = {"class": "none", "reason": "", "proposed_address": "", "proposed_postcode": "", "source": ""}
    if intro_address is None:
        return {**out, "reason": "intro_missing_or_unreadable"}
    postcode = str(intro_address.get("postcode") or "")
    if postcode:
        if _address_words(stored) == _address_words(" ".join(intro_address.get("lines") or [])):
            return {**out, "class": "restore", "proposed_address": f"{stored.rstrip(', ')}, {postcode}", "proposed_postcode": postcode, "source": "intro"}
        return {**out, "reason": "intro_address_differs_from_stored"}
    from documents import postcode_lookup

    if not lookup_live:
        parts = [x for x in stored.split(",") if x.strip()]
        feasible = len(parts) >= 2 and bool(re.match(r"\s*(?:(?:flat|apartment|apt|unit)\s+\w+\s*,\s*)?\d", stored, re.IGNORECASE))
        return {**out, "class": "would_lookup", "source": "lookup"} if feasible else {**out, "reason": "no_door_number_or_town_to_look_up"}
    completed, found = (lookup_fn or postcode_lookup.complete)(stored)
    if found is None:
        return {**out, "reason": "lookup_found_no_exact_house"}
    return {**out, "class": "lookup", "proposed_address": completed, "proposed_postcode": found.postcode, "source": "lookup"}


def _lacks_postcode(row: dict[str, Any]) -> bool:
    text = " ".join(str(row.get("address_text") or " ".join(str(row.get(f"address_line{i}") or "") for i in range(1, 5))).split())
    if not text or intro_fields.parse_address(text)["kind"] != "address":
        return False
    return not str(row.get("address_postcode") or "").strip() and not _POSTCODE_FULL.search(text.replace(",", " "))


def scan_postcodes(*, lookup_live: bool = False) -> dict[str, Any]:
    import io
    import sqlite3

    import clientdb_sql
    import ops_db
    from onboarding.pipeline import court_common as cc
    from pypdf import PdfReader

    conn = sqlite3.connect(str(ops_db.resolve_ops_db_path(None)))
    roots = {str(m): p for m, p in conn.execute("SELECT matter_id, folder_path FROM matter_onedrive_roots WHERE folder_path <> ''")}
    counts: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    proposals: list[dict[str, str]] = []
    masked: list[str] = []
    with clientdb_sql.get_connection() as db:
        cur = db.cursor()
        cur.execute(
            "SELECT mp.matter_party_id AS pid, mp.matter_id AS mid, mp.role AS role, mp.address_text AS address_text, "
            "mp.address_line1 AS address_line1, mp.address_line2 AS address_line2, mp.address_line3 AS address_line3, "
            "mp.address_line4 AS address_line4, mp.address_postcode AS address_postcode "
            "FROM matter_parties mp JOIN matters m ON m.matter_id = mp.matter_id WHERE m.closed_at IS NULL ORDER BY mp.matter_id")
        rows = [dict(zip(("pid", "mid", "role", "address_text", "address_line1", "address_line2", "address_line3", "address_line4", "address_postcode"), r)) for r in cur.fetchall()]
    gaps = [r for r in rows if _lacks_postcode(r)]
    intro_cache: dict[str, dict[str, Any] | None] = {}
    for row in gaps:
        mid = str(row["mid"])
        role = "respondent" if "respond" in str(row["role"] or "").lower() else "applicant"
        if mid not in intro_cache:
            intro_cache[mid] = None
            root = roots.get(mid)
            hit = conn.execute(
                "SELECT path FROM onedrive_items WHERE item_type='file' AND deleted_at_utc IS NULL AND name LIKE 'intro.%.pdf' AND path LIKE ? "
                "ORDER BY modified_utc DESC LIMIT 1", (f"{root.rstrip('/')}/%",)).fetchone() if root else None
            if hit:
                try:
                    text = "\n".join((pg.extract_text() or "") for pg in PdfReader(io.BytesIO(cc.download(hit[0]))).pages)
                    intro_cache[mid] = intro_fields.parse(text)
                except Exception:
                    intro_cache[mid] = None
        parsed = intro_cache[mid]
        intro_addr = (parsed or {}).get(role, {}).get("address") if parsed else None
        stored = str(row["address_text"] or " ".join(str(row.get(f"address_line{i}") or "") for i in range(1, 5)))
        verdict = classify_gap(role, stored, intro_addr, lookup_live=lookup_live)
        counts[verdict["class"]] += 1
        if verdict["reason"]:
            reasons[verdict["reason"]] += 1
        masked.append(f"<MATTER {mid}> {role} {verdict['class']}" + (f" ({verdict['reason']})" if verdict["reason"] else ""))
        if verdict["class"] in ("restore", "lookup"):
            proposals.append({"matter_id": mid, "party_id": str(row["pid"]), "role": role, "field": "address_text",
                              "proposed_address": verdict["proposed_address"], "proposed_postcode": verdict["proposed_postcode"], "source": verdict["source"]})
    return {"open_matter_parties": len(rows), "lacking_a_postcode": len(gaps), "counts": dict(counts), "reasons": dict(reasons),
            "masked": masked, "proposals": proposals, "lookup_live": lookup_live}


def write_proposals(proposals: list[dict[str, str]], path: Path) -> Path:
    import json
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"proposals": proposals}, indent=1))
    return path


def apply_proposals(proposals: list[dict[str, str]], approved_ids: set[str], *, owner_approved: bool, update_party: Any, flag: Any,
                    is_billed: Any, current_address: Any, client_name: Any) -> dict[str, int]:
    if not owner_approved:
        raise PermissionError(f"refused: --apply needs {OWNER_APPROVED_FLAG} and a file of approved matter ids")
    if not approved_ids:
        raise PermissionError("refused: the approved matter id file is empty")
    counts: Counter[str] = Counter()
    for row in proposals:
        mid = str(row["matter_id"])
        if mid not in approved_ids:
            counts["not_approved"] += 1
            continue
        billed, _why = is_billed(mid)
        if billed:
            counts["billed_refused"] += 1
            continue
        now = str(current_address(row["party_id"]) or "")
        if _POSTCODE_FULL.search(now.replace(",", " ")) or not now.strip() or not row["proposed_address"].startswith(now.rstrip(", ")):
            counts["changed_since_scan"] += 1
            continue
        note = RESTORE_NOTE if row["source"] == "intro" else LOOKUP_NOTE
        update_party(matter_id=mid, party_id=row["party_id"], fields={"address_text": row["proposed_address"]}, note=note, edited_by=CHANGED_BY)
        flag(matter_id=mid, client_name=client_name(mid), field_name="address_postcode" if row["role"] == "applicant" else "respondent_address",
             field_label="Postcode" if row["role"] == "applicant" else "Respondent address", value_snapshot=row["proposed_address"],
             flagged_by=CHANGED_BY, note=f"{note[0].upper()}{note[1:]}; check it.")
        counts["applied"] += 1
    return dict(counts)


def format_postcode_report(result: dict[str, Any], out_path: Path | None) -> str:
    c = result["counts"]
    lines = [f"open matters' stored parties read {result['open_matter_parties']}; lacking a postcode {result['lacking_a_postcode']}",
             f"  restore (the intro carries the postcode, address matches): {c.get('restore', 0)}",
             f"  lookup (found by the live lookup): {c.get('lookup', 0)}",
             f"  would look up (lookup not run): {c.get('would_lookup', 0)}",
             f"  none (left for a person): {c.get('none', 0)}"]
    for reason, count in sorted(result["reasons"].items(), key=lambda kv: -kv[1]):
        lines.append(f"      {count:4d}  {reason}")
    lines += ["", "masked rows:"] + [f"  {row}" for row in result["masked"][:60]]
    if len(result["masked"]) > 60:
        lines.append(f"  ... and {len(result['masked']) - 60} more")
    lines.append(f"\nthe live lookup {'WAS' if result['lookup_live'] else 'was not'} run")
    if out_path:
        lines.append(f"full proposals written to {out_path} (mode 0600, on this box); nothing was written to any record")
    return "\n".join(lines)


def _postcodes_main(argv: list[str]) -> int:
    import datetime as _dt

    parser = argparse.ArgumentParser(prog="intro_validate postcodes", description="Stored addresses with no postcode: what the intro or a lookup would restore (read-only unless applied).")
    parser.add_argument("--lookup-live", action="store_true", help="call the third-party lookup for the missing postcodes (only once the owner has said the setting is on)")
    parser.add_argument("--out", type=Path, default=None, help="where to write the full proposals (default /var/tmp/postcode-proposals-<date>.json)")
    parser.add_argument("--apply", action="store_true", help="write approved proposals (refused without --owner-approved and an approved-ids file)")
    parser.add_argument("--owner-approved", action="store_true", dest="owner_approved", help="the owner has reviewed the proposals file")
    parser.add_argument("--proposals", type=Path, default=None, help="with --apply: the proposals file")
    parser.add_argument("--approved-ids", type=Path, default=None, help="with --apply: a file of approved matter ids, one per line")
    args = parser.parse_args(argv)
    if args.apply:
        if not args.owner_approved or not args.approved_ids or not args.proposals:
            print(f"refused: --apply needs {OWNER_APPROVED_FLAG}, --proposals FILE and --approved-ids FILE", file=sys.stderr)
            return 2
        import json

        import clientdb_sql
        from onboarding.pipeline import billed
        from vergil import client_edits

        proposals = json.loads(args.proposals.read_text(encoding="utf-8"))["proposals"]
        ids = {ln.strip() for ln in args.approved_ids.read_text(encoding="utf-8").splitlines() if ln.strip()}

        def current(party_id: str) -> str:
            return next((str(p.get("address_text") or "") for pr in proposals if pr["party_id"] == party_id
                         for p in clientdb_sql.list_parties(pr["matter_id"]) if str(p.get("party_id")) == party_id), "")

        def name_of(matter_id: str) -> str:
            with clientdb_sql.get_connection() as db:
                cur = db.cursor()
                cur.execute("SELECT canonical_name FROM matters WHERE matter_id = ?", (matter_id,))
                row = cur.fetchone()
            return str(row[0]) if row else ""

        try:
            done = apply_proposals(proposals, ids, owner_approved=True, update_party=client_edits.update_party, flag=client_edits.flag_field_for_review,
                                   is_billed=lambda mid: billed.is_billed(mid), current_address=current, client_name=name_of)
        except PermissionError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print("applied: " + " ".join(f"{k}={v}" for k, v in sorted(done.items())))
        return 0
    result = scan_postcodes(lookup_live=args.lookup_live)
    out = args.out or Path(f"/var/tmp/postcode-proposals-{london_today().isoformat()}.json")
    write_proposals(result["proposals"], out)
    print(format_postcode_report(result, out))
    return 0


def main(argv: list[str] | None = None) -> int:
    args_in = list(sys.argv[1:] if argv is None else argv)
    if args_in and args_in[0] == "postcodes":
        return _postcodes_main(args_in[1:])
    parser = argparse.ArgumentParser(description="Measure the deterministic referral intro readings on a real sample (counts and masked shapes only).")
    parser.add_argument("--sample", type=int, default=150, help="how many recent intros to read (default 150)")
    parser.add_argument("--days", type=int, default=90, help="how far back (default 90 days)")
    args = parser.parse_args(args_in)
    print(format_report(measure(max(1, args.sample), max(1, args.days))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
