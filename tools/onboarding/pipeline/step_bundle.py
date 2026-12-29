from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import firm_profile
from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, REPO_ROOT_DIR, Context, result
from onboarding.pipeline import court_common as cc
from onboarding.pipeline import folder_guard
from vergil import confined_paths
from onboarding.pipeline import hearings as hh
import firm_pack

STEP = "bundle"
BUILDER = "BundleTool (case-forge/bundletool's CLI)"
REVIEWED = "reviewed"
REVIEWED_VARIANT = {"key": REVIEWED, "label": "I have reviewed the bundle"}
BUILD = "build"
AUTO_VARIANT = BUILD
AUTO_VARIANTS = ("email",)
VARIANTS = [{"key": BUILD, "label": "Build bundle"}]
BUNDLE_RULES = firm_pack.path("templates", "bundle.md")
KINDS = ("front", "applications", "court", "statements", "service")
DEFAULT_SECTIONS = (
    ("A", "PRELIMINARY DOCUMENTS", ("front",)),
    ("B", "APPLICATIONS AND ORDERS", ("applications", "court")),
    ("C", "STATEMENTS", ("statements",)),
    ("D", "OTHER DOCUMENTS", ("service",)),
)


def sections() -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    try:
        text = BUNDLE_RULES.read_text(encoding="utf-8")
        block = text.split("<!-- bundle-sections", 1)[1].split("-->", 1)[0]
    except (OSError, IndexError):
        return DEFAULT_SECTIONS
    out = []
    for line in block.strip().splitlines():
        parts = [part.strip() for part in line.split("|")]
        if len(parts) != 3 or not parts[0]:
            continue
        kinds = tuple(k.strip().lower() for k in parts[2].split(",") if k.strip())
        if not kinds or any(k not in KINDS for k in kinds):
            return DEFAULT_SECTIONS
        out.append((parts[0], parts[1], kinds))
    return tuple(out) or DEFAULT_SECTIONS


def bundle_name(ctx: Context, hearing: dict[str, Any]) -> str:
    return f"Bundle - DRAFT - {ctx.surname} - {hh.date_label(hearing)}.pdf"


def present_bundle_name(ctx: Context, hearing: dict[str, Any], folder: str) -> str:
    current = bundle_name(ctx, hearing)
    day = hh.date_of(hearing)
    if not folder or cc.find_file(ctx, [folder], current) or not day or hh.date_label(hearing) == str(hearing.get("hearing_date") or "")[:10]:
        return current
    older = f"Bundle - DRAFT - {ctx.surname} - {day.isoformat()}.pdf"
    return older if cc.find_file(ctx, [folder], older) else current


def due_date(hearing: dict[str, Any]) -> dt.date | None:
    day = hh.date_of(hearing)
    return hh.previous_working_day(day) if day else None


def is_due(hearing: dict[str, Any], today: dt.date | None = None) -> bool:
    return hh.date_of(hearing) is not None


AUTO_OFF_SUMMARY = "automatic bundles are switched off. Press the button to make one."


def switch_path() -> Path:
    import os

    override = os.environ.get("BUNDLE_SWITCH_PATH", "").strip()
    return Path(override) if override else Path(__file__).resolve().parents[3] / "telemetry" / "bundle-switch.json"


def auto_is_on() -> bool:
    try:
        state = json.loads(switch_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(state, dict) and state.get("on") is True


def auto_blocker(ctx: Context) -> str:
    from onboarding.pipeline import finished_papers

    if finished_papers.email_due(ctx, "bundle"):
        return ""
    return "" if auto_is_on() else AUTO_OFF_SUMMARY


def reviewed_key(hearing: dict[str, Any]) -> str:
    return f"{hh.instance(hearing)}/{REVIEWED}"


def to_build(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    done = cc.handled(ctx, STEP, db_path=db_path)
    return [h for h in hh.upcoming(ctx) if hh.instance(h) not in done]


def to_review(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    done = cc.handled(ctx, STEP, db_path=db_path)
    return [h for h in hh.all_hearings(ctx) if hh.instance(h) in done and reviewed_key(h) not in done]


def pending_instances(ctx: Context, *, db_path: Any = None) -> list[str]:
    from onboarding.pipeline import finished_papers as fp

    return (
        [hh.instance(h) for h in to_build(ctx, db_path=db_path) if is_due(h)]
        + [reviewed_key(h) for h in to_review(ctx, db_path=db_path)]
        + [fp.emailed_key(h) for h in fp.email_due(ctx, STEP, db_path=db_path)]
    )




def _items(ctx: Context, path: str) -> list[dict[str, Any]]:
    return [dict(i, _path=f"{path}/{i['name']}") for i in (cc.listing(ctx, path) or []) if "file" in i]


def _pdf(item: dict[str, Any]) -> bool:
    return str(item.get("name") or "").lower().endswith(".pdf") and not cc.is_c8(str(item.get("name") or ""))


_COPY_NAME = re.compile(r"^(?P<base>.+?) \((?P<n>\d+)\)(?P<tail>(?: - [^()]*)?\.pdf)$", re.I)


def one_of_each_copy(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    best: dict[str, tuple[int, dict[str, Any]]] = {}
    for item in items:
        m = _COPY_NAME.match(str(item.get("name") or ""))
        key = (m["base"] + m["tail"]).lower() if m else str(item.get("name") or "").lower()
        n = int(m["n"]) if m else 1
        if key not in best or n < best[key][0]:
            best[key] = (n, item)
    keep = {id(v[1]) for v in best.values()}
    return [i for i in items if id(i) in keep]


def virtual_scan_names(ctx: Context) -> set[str]:
    from documents import virtual_scanner

    return {s["file_name"].lower() for s in virtual_scanner.scans_for(ctx.matter_id) if s["status"] == "filed" and s["file_name"]}


def _same_name(name: str) -> str:
    return re.sub(r"[\s._-]+", ".", str(name or "").lower())


NOT_A_BUNDLE_PAPER = re.compile(
    r"privacy[\s_-]*notice|special[\s_-]*safety|safety[\s_-]*arrangements|cover[\s_-]*letter|^fl415(?![a-z0-9])|leaflet|top[\s_-]*tips|"
    r"president",
    re.I,
)
_STATEMENT_NAME = re.compile(r"(?:^|\s)ws\d*[\s._-]|witness[\s_-]*statement", re.I)
_MAYBE_LEAFLET_NAME = re.compile(r"letter|information|guide|leaflet|safeguarding", re.I)
_LEAFLET_OPENINGS = re.compile(
    r"^\W*(?:official\W+)*(?:an important message\b.{0,40}dear parent|important information about cafcass|"
    r"as the most senior judge in the family court)",
    re.I | re.S,
)


def is_generic_leaflet_text(text: str) -> bool:
    return bool(_LEAFLET_OPENINGS.search(" ".join(str(text or "").split())[:400]))


def _not_a_leaflet(item: dict[str, Any]) -> bool:
    name = str(item.get("name") or "")
    if not _MAYBE_LEAFLET_NAME.search(name):
        return True
    try:
        from onboarding.pipeline import client_letters as cl

        return not is_generic_leaflet_text(cl.pdf_text(cc.download(item["_path"]))[:2000])
    except Exception:
        return True


_PORTAL_DRAFT = re.compile(r"^draft[\s_-]+", re.I)
_DA_APPLICATION_NAME = re.compile(r"^(?:draft[\s_-]+)?(?:da|domestic[\s_-]*abuse)[\s_-]*application(?![a-z])", re.I)
_COURT_REPLY_PREFIX = re.compile(r"^court reply \d+(?:-\d+)? ", re.I)


def paper_key(name: str) -> str:
    stem = re.sub(r"\.pdf$", "", _COURT_REPLY_PREFIX.sub("", str(name or "")), flags=re.I)
    return _same_name(re.sub(r"[\s._-]*sealed\b", "", stem, flags=re.I))


def real_papers(court: list[dict[str, Any]], applications: list[dict[str, Any]], statements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = {paper_key(i["name"]) for i in applications}
    out = []
    for item in court:
        name = str(item.get("name") or "")
        key = paper_key(name)
        if NOT_A_BUNDLE_PAPER.search(name) or key in seen or (statements and _STATEMENT_NAME.search(name)):
            continue
        seen.add(key)
        out.append(item)
    return out


def prefer_sealed(items: list[dict[str, Any]], court: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sealed: dict[str, dict[str, Any]] = {}
    for item in court:
        name = str(item.get("name") or "")
        if re.search(r"\bsealed\b", name, re.I):
            key = paper_key(name)
            if key not in sealed or (_COURT_REPLY_PREFIX.match(str(sealed[key].get("name") or "")) and not _COURT_REPLY_PREFIX.match(name)):
                sealed[key] = item
    out, seen = [], set()
    for item in items:
        chosen = sealed.get(paper_key(str(item.get("name") or "")), item)
        if id(chosen) not in seen:
            seen.add(id(chosen))
            out.append(chosen)
    return out


_STATEMENT_OF_SERVICE_FILE = re.compile(r"(?<![a-z])soas(?![a-z])|statement[\s_-]*of[\s_-]*service", re.I)
_NOT_A_FILED_STATEMENT = re.compile(r"unsigned|blank|draft|fl\s*415", re.I)


def is_statement_of_service_file(name: str) -> bool:
    return bool(_STATEMENT_OF_SERVICE_FILE.search(name)) and not _NOT_A_FILED_STATEMENT.search(name)


def _process_server_statements(ctx: Context) -> list[dict[str, Any]]:
    try:
        return [i for p in cc.process_server_folders(ctx) for i in _items(ctx, p) if _pdf(i) and is_statement_of_service_file(i["name"])]
    except Exception:
        return []


def kinds_of(ctx: Context, folder: str) -> dict[str, list[dict[str, Any]]]:
    codes = cc.order_codes(ctx)
    here = _items(ctx, folder) if folder else []
    virtual = virtual_scan_names(ctx)
    orders = one_of_each_copy([i for p in cc.court_orders_folders(ctx) for i in _items(ctx, p) if i["name"].lower() not in virtual])
    finals = {_same_name(n) for n in cc.final_form_names(ctx, codes)}
    statement = re.compile(r"statement", re.I)
    not_statement = re.compile(r"statement of service|^bundle|^case[\s_-]*summary", re.I)
    applications = [i for p in cc.form_paths(ctx) for i in _items(ctx, p) if _same_name(i["name"]) in finals]
    if cc.needs_fl401(codes) and not any(re.match(r"(?i)fl401", i["name"]) for i in applications):
        portal = [i for p in cc.form_paths(ctx) for i in _items(ctx, p) if _pdf(i) and _DA_APPLICATION_NAME.match(i["name"])]
        applications += sorted(portal, key=lambda i: bool(_PORTAL_DRAFT.match(i["name"])))[:1]
    statements = [i for p in markers_paths(ctx) for i in _items(ctx, p) if i["name"].lower() in cc.finished_name_aliases(cc.signed_ws_name(ctx))] + [
        i for i in here if _pdf(i) and statement.search(i["name"]) and not not_statement.search(i["name"])
    ]
    court = [i for i in orders if _pdf(i) and " email-" not in i["name"].lower() and not i["name"].lower().startswith("sos ")]
    applications = prefer_sealed(applications, court)
    statements = prefer_sealed(statements, court)
    return {
        "front": [i for i in here if _pdf(i) and re.search(r"case[\s_-]*summary|chronology", i["name"], re.I)],
        "applications": applications,
        "court": [i for i in real_papers([i for i in court if not re.match(r"sos \d+-\d+ ", i["name"], re.I)], applications, statements) if _not_a_leaflet(i)],
        "statements": statements,
        "service": [i for i in orders if _pdf(i) and re.match(r"sos \d+-\d+ ", i["name"], re.I)]
        + _process_server_statements(ctx),
    }


_APPLICATION_FORM_NAME = re.compile(
    r"^(?:court reply \d+(?:-\d+)? )?(?:(?:fl401|c100|c1a)(?![0-9])|(?:draft[\s_-]+)?(?:da|domestic[\s_-]*abuse)[\s_-]*application(?![a-z]))", re.I
)


def is_application_form(name: str) -> bool:
    return bool(_APPLICATION_FORM_NAME.match(str(name or "").strip()))


def papers(ctx: Context, hearing: dict[str, Any], folder: str) -> dict[str, list[dict[str, Any]]]:
    found = kinds_of(ctx, folder)
    out: dict[str, list[dict[str, Any]]] = {}
    for label, _name, kinds in sections():
        out[label] = [i for k in kinds for i in sorted(found[k], key=lambda i: (0 if is_application_form(i["name"]) else 1, str(i.get("lastModifiedDateTime") or "")))]
    return out


def _has(sections_found: dict[str, list[dict[str, Any]]], kind: str) -> bool:
    labels = {label for label, _n, kinds in sections() if kind in kinds}
    return any(sections_found.get(label) for label in labels)


def _prints_a_court(name: Any) -> bool:
    from documents.court_heading import court_place

    place = court_place(str(name or ""))
    return bool(place) and not re.search(r"\bTBC\b|TO BE CONFIRMED", place, re.I)


def with_court(ctx: Context, hearing: dict[str, Any], found: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    if _prints_a_court(hearing.get("court")):
        return hearing
    from documents.court_of_record import extract_court_from_text
    from onboarding.pipeline import client_letters as cl

    labels = [label for label, _n, kinds in sections() if "court" in kinds]
    items = [i for label in labels for i in found.get(label) or [] if not is_application_form(i["name"])]
    for item in sorted(items, key=lambda i: str(i.get("lastModifiedDateTime") or ""), reverse=True):
        try:
            court = extract_court_from_text(cl.pdf_text(cc.download(item["_path"])))
        except Exception:
            continue
        if _prints_a_court(court):
            return {**hearing, "court": court}
    return hearing


def gaps(ctx: Context, hearing: dict[str, Any], found: dict[str, list[dict[str, Any]]], fetched: dict[str, bytes] | None = None) -> list[str]:
    out = []
    if not _prints_a_court(hearing.get("court")):
        out.append("no court is named on the calendar or in the court's papers")
    applications = [i for items in found.values() for i in items if is_application_form(i["name"])]
    if not applications:
        out.append("no application form was found, so none is in the bundle")
    elif any(_PORTAL_DRAFT.match(i["name"]) for i in applications):
        out.append("the application is the portal's draft copy: check it is what was submitted")
    if unsigned_fp9(ctx):
        out.append("the FP9 on file is not signed")
    shown = [i["name"] for items in found.values() for i in items if cc.c8_details_in(ctx, i["name"], (fetched or {}).get(i["_path"], b""))]
    if shown:
        out.append(f"C8: the client's own details show in {', '.join(shown[:3])}{' and others' if len(shown) > 3 else ''}; redact them before anyone but the court has the bundle")
    return out


_FP9_NAME = re.compile(r"(?<![a-z0-9])fp\s?9(?![0-9])", re.I)


def unsigned_fp9(ctx: Context) -> bool:
    from documents.pdf_signature import pdf_is_signed

    try:
        forms = [i for p in cc.form_paths(ctx) for i in _items(ctx, p) if _pdf(i) and _FP9_NAME.search(i["name"])]
        return bool(forms) and all(pdf_is_signed(cc.download(i["_path"])) is False for i in forms)
    except Exception:
        return False


def _court_papers(sections_found: dict[str, list[dict[str, Any]]]) -> bool:
    return _has(sections_found, "applications") or _has(sections_found, "court")


def _front_complete(ctx: Context, hearing: dict[str, Any], folder: str) -> bool:
    there = [n.lower() for n in cc.files_in(ctx, folder) if n.lower().endswith(".pdf")] if folder else []
    return any(re.search(r"case[\s_-]*summary", n) for n in there) and any("chronology" in n for n in there)


def markers_paths(ctx: Context) -> list[str]:
    from onboarding.pipeline import markers

    return markers.clients_docs_paths(ctx)


_DATE_IN_NAME = re.compile(r"(?<!\d)(\d{1,2})[./](\d{1,2})[./](\d{4}|\d{2})(?!\d)")
_FORM_TITLES = {"FL401": "FL401 Application", "C100": "C100 Application", "C1A": "C1A Allegations of Harm and Domestic Abuse"}


def _date_in_name(name: str) -> dt.date | None:
    found = _DATE_IN_NAME.search(name)
    if not found:
        return None
    year = int(found.group(3))
    try:
        return dt.date(year + 2000 if year < 100 else year, int(found.group(2)), int(found.group(1)))
    except ValueError:
        return None


_MONTHS = {m.lower(): i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"], start=1)}
_TEXT_DATES = (
    re.compile(r"ordered on (\d{1,2})(?:st|nd|rd|th)? ([A-Za-z]{3,9}) (\d{4})", re.I),
    re.compile(r"date issued[^:\n]*:\s*(\d{1,2}) ([A-Za-z]{3,9}) (\d{4})", re.I),
    re.compile(r"\bon (\d{1,2})(?:st|nd|rd|th)? ([A-Za-z]{3,9}) (\d{4})\s*$", re.I | re.M),
)


def text_date(data: bytes) -> str:
    try:
        from pypdf import PdfReader

        text = PdfReader(io.BytesIO(data)).pages[0].extract_text() or ""
    except Exception:
        return ""
    for pattern in _TEXT_DATES:
        found = pattern.search(text)
        if found:
            month = _MONTHS.get(found.group(2).lower()) or _MONTHS.get(next((m for m in _MONTHS if m.startswith(found.group(2).lower()[:3])), ""))
            try:
                return dt.date(int(found.group(3)), int(month), int(found.group(1))).isoformat() if month else ""
            except ValueError:
                return ""
    return ""


_SIGNED_DATE = re.compile(r"\b(?:dated?|signed)\b[^0-9\n]{0,20}(\d{1,2})(?:st|nd|rd|th)?[\s./-]+([A-Za-z]{3,9}|\d{1,2})[\s./-]+(\d{4})", re.I)


def signed_date(data: bytes) -> str:
    try:
        from pypdf import PdfReader

        text = PdfReader(io.BytesIO(data)).pages[-1].extract_text() or ""
    except Exception:
        return ""
    for found in reversed(list(_SIGNED_DATE.finditer(text))):
        day, month, year = found.group(1), found.group(2), found.group(3)
        number = int(month) if month.isdigit() else _MONTHS.get(month.lower()) or _MONTHS.get(next((m for m in _MONTHS if m.startswith(month.lower()[:3])), ""))
        try:
            return dt.date(int(year), int(number), int(day)).isoformat() if number else ""
        except ValueError:
            continue
    return ""


_FORM_CODE = re.compile(r"\b(fl\s?401|c100|c1a)\b", re.I)


def form_identity(data: bytes) -> tuple[str, int] | None:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        text = reader.pages[0].extract_text() or ""
        pages = len(reader.pages)
    except Exception:
        return None
    found = _FORM_CODE.search(" ".join(text.split())[:500])
    if not found or pages < 6:
        return None
    return re.sub(r"\s+", "", found.group(1)).upper(), pages


_NAMED_FORMS = (
    (re.compile(r"\bc\s*6\b|_c6\b|notice[\s_-]*of[\s_-]*hearing[\s_-]*\(?\s*ca\b", re.I), "Notice of Hearing (C100 application)"),
    (re.compile(r"hearing[\s_-]*notice", re.I), "Notice of Hearing"),
    (re.compile(r"fl\s*402|notice[\s_-]*of[\s_-]*proceedings|notice[\s_-]*of[\s_-]*hearing", re.I), "Notice of Proceedings (FL402)"),
    (re.compile(r"fl\s*404\s*b|\border\b|listing[\s_-]*order|blank[\s_-]*order", re.I), "Order"),
)


def entry_title_and_date(ctx: Context, hearing: dict[str, Any], item: dict[str, Any], own_date: str = "") -> tuple[str, str]:
    name = str(item.get("name") or "")
    stem = Path(name).stem
    if re.search(r"case[\s_-]*summary", stem, re.I):
        return "Case Summary", ""
    if re.search(r"chronology", stem, re.I):
        return "Chronology", ""
    tidy = re.sub(r"^\d+[a-z]?\s*[-.]\s*", "", stem).strip()
    named = _date_in_name(tidy)
    date = own_date or (named.isoformat() if named else str(item.get("lastModifiedDateTime") or "")[:10])
    day = dt.date.fromisoformat(date) if date else None
    form = re.match(r"(?i)(fl401|c100|c1a)(?![0-9])", tidy)
    if form:
        return _FORM_TITLES[form.group(1).upper()], date
    if _DA_APPLICATION_NAME.match(tidy):
        return _FORM_TITLES["FL401"], date
    if name.lower() in cc.finished_name_aliases(cc.signed_ws_name(ctx)) or paper_key(name) == paper_key(cc.signed_ws_name(ctx)):
        return "Applicant's Witness Statement", date
    if re.match(r"(?i)sos\b", tidy):
        return "Statement of Service", date
    for pattern, title in _NAMED_FORMS:
        if pattern.search(tidy):
            if title == "Order":
                return (f"Order of {day.day} {day:%B %Y}" if day else "Order"), date
            return title, date
    return tidy or stem, date


def bundle_title(hearing: dict[str, Any]) -> str:
    day = hh.date_of(hearing)
    return f"BUNDLE FOR HEARING ON {day:%d.%m.%Y}" if day else "BUNDLE"


def add_cover_bookmark(data: bytes, label: str = "Cover") -> bytes:
    from pypdf import PdfReader, PdfWriter

    def readd(writer, reader, items, parent=None):
        last = None
        for item in items:
            if isinstance(item, list):
                readd(writer, reader, item, last)
            else:
                last = writer.add_outline_item(item.title, reader.get_destination_page_number(item), parent=parent)

    try:
        reader = PdfReader(io.BytesIO(data))
        if any(not isinstance(i, list) and str(i.title).strip().lower() == label.lower() for i in reader.outline):
            return data
        writer = PdfWriter(clone_from=reader)
        writer._root_object.pop("/Outlines", None)
        writer.add_outline_item(label, 0)
        readd(writer, reader, reader.outline)
        out = io.BytesIO()
        writer.write(out)
        return out.getvalue()
    except Exception:
        return data


def all_case_numbers(ctx: Context, hearing: dict[str, Any]) -> str:
    from onboarding.pipeline import bundle_front

    return bundle_front._case_number(ctx, hearing)


def cover_config(ctx: Context, hearing: dict[str, Any]) -> dict[str, Any]:
    from documents.court_heading import court_line, matter_lines

    applicant, respondent = ctx.client_name, str(ctx.respondent or "").strip()
    case_ref = all_case_numbers(ctx, hearing)
    matter = matter_lines(cc.order_codes(ctx))
    return {
        "pageOptions.generateCover": True,
        "pageOptions.coversheet": False,
        "pageOptions.coverSource": "generated",
        "cover.layout": "classic",
        "cover.courtName": court_line(str(hearing.get("court") or "").strip()).upper(),
        "cover.matterOf": "\n".join(matter),
        "cover.caseNumberLine": "own",
        "cover.caseNumberAlign": "centre",
        "cover.headingAlign": "centre",
        "cover.partyAlign": "centre",
        "cover.partyLabelPlacement": "inline",
        "cover.partyJoiner": "-and-",
        "cover.titleLines": "double",
        "cover.applicantName": applicant.upper(),
        "cover.respondentName": respondent.upper(),
        "cover.partyLabel1": "Applicant",
        "cover.partyLabel2": "Respondent",
        "cover.claimNumber": case_ref,
        "cover.bundleTitle": bundle_title(hearing),
        "cover.author": "",
    }


def manifest(ctx: Context, hearing: dict[str, Any], found: dict[str, list[dict[str, Any]]], names: dict[str, str], pages: dict[str, int], own_dates: dict[str, str] | None = None) -> dict[str, Any]:
    case_ref = all_case_numbers(ctx, hearing)
    config = {
        "heading.bundleTitle": bundle_title(hearing),
        "heading.projectName": f"{ctx.client_name} v {ctx.respondent}" if str(ctx.respondent or "").strip() else cc.case_name(ctx),
        "heading.author": firm_profile.load_profile().firm_name,
        "heading.claimNumber": case_ref,
        "heading.fontSize": "medium",
        **cover_config(ctx, hearing),
        "index.outlineItemStyle": "plain",
        "pageOptions.printableBundle": False,
        "pageOptions.pageSize": "a4",
        "index.dateStyle": "DD Mon. YYYY",
        "index.headingText": "INDEX",
        "index.fontFace": "sansSerif",
        "pageNumbering.numberingStyle": "PageX",
        "pageNumbering.alignment": "centre",
    }
    out_sections = []
    for n, (label, title, _kinds) in enumerate(sections(), start=1):
        files = [
            {
                "filename": names[i["_path"]],
                "title": entry_title_and_date(ctx, hearing, i, (own_dates or {}).get(i["_path"], ""))[0],
                "date": entry_title_and_date(ctx, hearing, i, (own_dates or {}).get(i["_path"], ""))[1],
                "pageCount": pages[i["_path"]],
            }
            for i in found[label]
        ]
        if files:
            out_sections.append({"sectionID": f"{n:04d}", "sectionLabel": label, "sectionName": title, "files": files})
    return {"config": config, "sections": out_sections}


def page_count(data: bytes) -> int:
    from pypdf import PdfReader

    return len(PdfReader(io.BytesIO(data)).pages)


def _renderer():
    tools_dir = str(REPO_ROOT_DIR / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    from caseforge_cli import bundle_render

    return bundle_render


def render(manifest_path: Path, docs_dir: Path, output: Path) -> dict[str, Any]:
    server = _renderer()
    checked = server.validate_bundle_manifest(str(manifest_path))
    if not checked.get("ok"):
        return {"ok": False, "error": str(checked.get("error") or "the manifest did not validate")}
    built = server.render_bundle(str(manifest_path), str(docs_dir), str(output))
    if not built.get("ok"):
        return {"ok": False, "error": str(built.get("error") or built.get("stderr") or "the renderer failed")[:200]}
    return {"ok": True}




def status(ctx: Context) -> dict[str, Any]:
    from onboarding.pipeline import finished_papers as fp

    mail = fp.email_due(ctx, STEP)
    if mail:
        h = mail[0]
        _where_, finished = fp.finished_file(ctx, h, STEP)
        return result(
            "todo",
            f"{finished} is finished (DRAFT is out of its name). Ready to draft its email to the court.",
            ["Made as an AI DRAFTED draft from the firm's sent precedent, with the finished file attached. Nothing is sent."],
            can_run=True,
            run_label="Draft the email",
            variants=[fp.EMAIL_VARIANT],
            actor=ACTOR_FLOW,
        )
    review = to_review(ctx)
    if review:
        h = review[0]
        return result(
            "attention",
            f"The bundle for the hearing on {hh.long_date(h)} is built. Review it, then press \"I have reviewed the bundle\".",
            [f"{bundle_name(ctx, h)} in {hh.folder_name(ctx, h)}.", "The review records its page count for billing."],
            can_run=True,
            run_label="I have reviewed the bundle",
            variants=[REVIEWED_VARIANT],
            actor=ACTOR_YOU,
            idle=True,
        )
    waiting = to_build(ctx)
    if not waiting:
        if hh.all_hearings(ctx) and cc.handled(ctx, STEP):
            return result("done", "A bundle is built and reviewed for every listed hearing.", can_run=False, idle=True)
        return result("blocked", f"{hh.no_hearing(ctx) or 'No hearing is listed yet.'} There is no bundle to build.", [f"Built with {BUILDER}."], can_run=False, actor=ACTOR_FLOW, idle=True)
    due = [h for h in waiting if is_due(h)]
    if not due:
        h = waiting[0]
        when = due_date(h)
        return result(
            "blocked",
            f"The bundle for the hearing on {hh.long_date(h)} is made when counsel is booked, or on {when.day} {when:%B %Y} if not." if when else "Waiting for the hearing date.",
            can_run=False,
            actor=ACTOR_FLOW,
            idle=True,
        )
    h = due[0]
    folder = hh.hearing_folder(ctx, h)
    found = papers(ctx, h, folder)
    detail = [f"Saved as {bundle_name(ctx, h)} in {hh.folder_name(ctx, h)}{'' if folder else ' (the folder is made)'}. Nothing is replaced."]
    detail += [f"Section {label}: {len(found[label])} document(s)." for label, _t, _k in sections()]
    if not _front_complete(ctx, h, folder):
        detail.append("The case summary and chronology are made first, from the record and the papers (one model call); anything not on file is TBC for you to fill.")
    if not _court_papers(found):
        return result("blocked", "There are no applications or court orders on file to bundle yet.", detail, can_run=False, actor=ACTOR_YOU, idle=True)
    return result("todo", f"Ready to build the bundle for the hearing on {hh.long_date(h)}.", detail, can_run=True, run_label="Build bundle", variants=VARIANTS, actor=ACTOR_FLOW)


def _review(ctx: Context, by: str) -> dict[str, Any]:
    from billing import billing_items, rates

    review = to_review(ctx)
    if not review:
        return {"ok": False, "summary": "No built bundle is waiting for review."}
    h = review[0]
    folder = hh.hearing_folder(ctx, h)
    name = present_bundle_name(ctx, h, folder)
    path = f"{folder}/{name}" if folder else ""
    if not path or not cc.find_file(ctx, [folder], name):
        return {"ok": False, "summary": f"{bundle_name(ctx, h)} is not in the hearing folder. If the bundle was made by hand, mark this step done."}
    pages = page_count(cc.download(path))
    work = f"bundle:{hh.instance(h)}"[:64]
    if not billing_items.item_id_for_work(ctx.matter_id, work, "bundle_pages"):
        billing_items.record_item(
            matter_id=ctx.matter_id,
            item_date=hh.london_today().isoformat(),
            category="bundle_pages",
            description=f"Bundle for the hearing on {hh.long_date(h)} ({pages} pages)",
            quantity=pages,
            work_id=work,
            source_file=name,
            client_name=ctx.client_name,
        )
    postage = "" if rates.BUNDLE_POSTAGE_RATE is not None else " Postage and packaging not billed: rate TBC."
    return {"ok": True, "summary": f"Bundle reviewed by {by or 'a person'}: {pages} pages billed.{postage}", "instance": reviewed_key(h)}


def _build(ctx: Context) -> dict[str, Any]:
    import graph_files


    due = [h for h in to_build(ctx) if is_due(h)]
    if not due:
        return {"ok": False, "summary": "No bundle is due to be built now."}
    h = due[0]
    token = ctx.token()
    folder = hh.hearing_folder(ctx, h)
    try:
        if not folder:
            folder_guard.before_write()
            graph_files.create_folder(ctx.folder_path, hh.folder_name(ctx, h), token)
            folder = f"{ctx.folder_path}/{hh.folder_name(ctx, h)}"
        if cc.find_file(ctx, [folder], present_bundle_name(ctx, h, folder)):
            return {"ok": True, "summary": f"{present_bundle_name(ctx, h, folder)} was already there. Nothing was replaced.", "instance": hh.instance(h)}
        on_file = papers(ctx, h, folder)
        if not _court_papers(on_file):
            return {"ok": False, "summary": "Nothing was built: there are no applications or court orders on file yet."}
        h = with_court(ctx, h, on_file)
        front_note = ""
        if not _front_complete(ctx, h, folder):
            from onboarding.pipeline import bundle_front

            try:
                front = bundle_front.make(ctx, h, folder, token)
            except bundle_front.FrontMatterError as exc:
                front_note = f" The case summary and chronology were not made ({exc}); Section A is short of them."
            else:
                ctx._cache.pop(f"children:{folder}", None)
                if front["flagged"]:
                    front_note = " Fill before it goes anywhere: " + "; ".join(front["flagged"][:4]) + "."
        found = papers(ctx, h, folder)
        sections_list = sections()
        with tempfile.TemporaryDirectory(prefix="caseflow-bundle-", dir=confined_paths.render_root()) as tmp:
            docs = Path(tmp) / "docs"
            docs.mkdir()
            names: dict[str, str] = {}
            pages: dict[str, int] = {}
            seen_hashes: set[str] = set()
            seen_forms: set[tuple[str, int]] = set()
            fetched: dict[str, bytes] = {}
            for label, _t, _k in sections_list:
                kept = []
                for item in found[label]:
                    data = cc.download(item["_path"])
                    digest = hashlib.sha256(data).hexdigest()
                    if digest in seen_hashes:
                        continue
                    identity = form_identity(data)
                    if identity and identity in seen_forms:
                        continue
                    seen_hashes.add(digest)
                    if identity:
                        seen_forms.add(identity)
                    fetched[item["_path"]] = data
                    kept.append(item)
                found[label] = kept
            by_kind = kinds_of(ctx, folder)
            statement_paths = {i["_path"] for i in by_kind["statements"]}
            own_dates = {p: text_date(d) or (signed_date(d) if p in statement_paths else "") for p, d in fetched.items()}
            rank = {i["_path"]: n for n, kind in enumerate(KINDS) for i in by_kind[kind]}
            for label, _t, _k in sections_list:
                found[label] = sorted(found[label], key=lambda i: (rank.get(i["_path"], len(KINDS)), 0 if is_application_form(i["name"]) else 1, own_dates.get(i["_path"]) or str(i.get("lastModifiedDateTime") or "")[:10]))
            missing = gaps(ctx, h, found, fetched)
            for n, item in enumerate((i for label, _t, _k in sections_list for i in found[label]), start=1):
                data = fetched[item["_path"]]
                names[item["_path"]] = f"{n:03d}.pdf"
                (docs / names[item["_path"]]).write_bytes(data)
                pages[item["_path"]] = page_count(data)
            manifest_path = Path(tmp) / "manifest.json"
            manifest_path.write_text(json.dumps(manifest(ctx, h, found, names, pages, own_dates)), encoding="utf-8")
            output = Path(tmp) / bundle_name(ctx, h)
            built = render(manifest_path, docs, output)
            if not built["ok"]:
                return {"ok": False, "summary": f"The bundle was not built: {built['error']}"}
            saved = cc.upload_new(add_cover_bookmark(output.read_bytes()), f"{folder}/{bundle_name(ctx, h)}", token)
    except graph_files.GraphFileSafetyError:
        return {"ok": False, "summary": cc.GUARD_REFUSED}
    gap_note = f" Put right first: {'; '.join(missing)}." if missing else ""
    head = "Built" if saved == "created" else "Already there:"
    return {
        "ok": True,
        "summary": f"{head} {bundle_name(ctx, h)} in {folder.rsplit('/', 1)[-1]}, {sum(pages.values())} pages. Review it.{gap_note}{front_note}"[:500],
        "instance": hh.instance(h),
    }


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    from onboarding.pipeline import finished_papers as fp

    if variant == fp.EMAIL:
        mail = fp.email_due(ctx, STEP)
        if not mail:
            return {"ok": False, "summary": "No finished paper is waiting for its email."}
        return fp.draft_email(ctx, mail[0], STEP)
    if variant == REVIEWED:
        return _review(ctx, by)
    return _build(ctx)
