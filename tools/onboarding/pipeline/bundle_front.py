from __future__ import annotations

import io
import json
import re
from typing import Any

from onboarding.pipeline import REPO_ROOT_DIR, Context
from onboarding.pipeline import court_common as cc
from onboarding.pipeline import hearings as hh
from documents import doc_properties
import firm_pack

TBC = "TBC"
COURT_TEMPLATE = firm_pack.path("templates", "Court-Case-File-Summary-Template.md")
CHRONOLOGY_TEMPLATE = firm_pack.path("templates", "Chronology-Template.md")
MAX_SOURCE_CHARS = 40000

PROMPT = """You extract facts for a family court bundle's case summary and chronology, in British English.

Use ONLY facts stated in the documents below. Never infer, never guess, never invent a date, an event,
an order or an outcome. A fact the documents do not state is exactly "TBC". No addresses, phone numbers
or email addresses. Neutral words: "the Applicant", "the Respondent". No em dashes. No abuse labels or
severity words. Neutral and procedural throughout: never set out an allegation, an incident or anyone's conduct,
in the summary or in the chronology (the Court is referred to the witness statement for the account of events).

The case summary and chronology follow this template (its comments are instructions to you):
{template}

The chronology follows these rules:
{chronology_rules}

Already known from the matter record (do not repeat these as chronology rows): {known}

Answer with JSON only:
{{"relationship": "one line: when it started and ended, married or not, or TBC",
  "applications": ["one line per application before the court, e.g. FL401 for a Non-Molestation Order"],
  "background": ["at most 3 short neutral paragraphs: whether the parties have children, what the court decided on the application (and any hearing it listed), and nothing already said in applications; no allegations, no incidents, no police references, no participation directions"],
  "chronology": [{{"date": "DD.MM.YYYY, or MM.YYYY or YYYY when that is all the documents state", "event": "...", "outcome": "... or empty", "source": "document name"}}]}}
Filing: the application was filed on the date the court's own papers or the application form give, never the date a referral or enquiry reached the firm. State the relationship dates once, in the relationship line only, and the filing once, in applications only. Never give the applicant's reason for any application or for asking for it without notice. Never a row for the client seeking or receiving legal assistance, or any other step that is not a court event. A listing is dated the day the court issued the notice, not the day of the hearing; if the papers do not state that day, leave the row out. Every date in the answer is DD.MM.YYYY.
Chronology rows are confirmed facts only: births, the start and end of the relationship (a year alone, as the statement
gives it, e.g. "2010: The parties' relationship began." and "2026: The parties separated."), a marriage, filings, court
orders and listings, and hearings. An event whose date the documents do not state at all is left out of the chronology,
never written as TBC. The hearing now listed is one short row, its type only ("Directions Appointment."), with no court or
address. Use the hearing's type as the court's own order or notice names it. A notice of proceedings or of hearing only lists a hearing: never say the court made, granted, refused or did not make an order unless an order in the documents says so. Never an incident or allegation, never a deadline set for a party, never a cover letter or
other administrative letter, never a police reference.

DOCUMENTS:
{sources}
"""


COST_LIMIT_MESSAGE = "the model's spending limit is used up, so the case summary and chronology cannot be made until it is topped up or resets"


class FrontMatterError(RuntimeError):
    pass


def names(ctx: Context) -> tuple[str, str]:
    return f"Case Summary - {ctx.surname}", f"Chronology - {ctx.surname}"


def file_names(ctx: Context, hearing: dict[str, Any]) -> tuple[str, str]:
    from onboarding.pipeline import hearings as hh

    date = hh.date_label(hearing)
    summary, chronology = names(ctx)
    return f"{summary} - {date}", f"{chronology} - {date}"




def record_facts(ctx: Context) -> dict[str, Any]:
    from documents import draft_orders as fl

    parties = fl.load_parties(ctx.matter_id)
    applicant = fl.party_by_role(parties, {"applicant", "client"})
    respondent = fl.party_by_role(parties, {"respondent", "respondant", "other party"})
    children = [
        {"name": fl.clean_text(c.get("child_name") or " ".join(str(c.get(k) or "") for k in ("name_first", "name_middle", "name_last"))), "dob": fl._dmy(c.get("dob_iso"))}
        for c in fl.load_children(ctx.matter_id)
    ]
    return {
        "applicant": ctx.client_name,
        "applicant_dob": fl._dmy(applicant.get("dob_iso")),
        "respondent": fl.clean_text(respondent.get("display_name") or ctx.respondent),
        "respondent_dob": fl._dmy(respondent.get("dob_iso")),
        "children": [c for c in children if c["name"]],
        "orders": cc.order_phrase(cc.order_codes(ctx)),
        "codes": cc.order_codes(ctx),
    }


def _name_words(name: str) -> list[str]:
    return re.findall(r"[a-z]+", str(name or "").lower())


def _named_in(name: str, text: str) -> bool:
    words = _name_words(name)
    low = " ".join(_name_words(text))
    return bool(words) and all(re.search(rf"\b{re.escape(w)}\b", low) for w in words)


def check_children(children: list[dict[str, str]], text: str) -> list[dict[str, str]]:
    groups: dict[str, list[dict[str, str]]] = {}
    for child in children:
        groups.setdefault(child.get("dob") or f"no-dob:{id(child)}", []).append(child)
    keep: set[int] = set()
    for rows in groups.values():
        if len(rows) == 1:
            keep.add(id(rows[0]))
            continue
        named = [c for c in rows if _named_in(c["name"], text)]
        keep.update(id(c) for c in (named or rows[:1]))
    return [c for c in children if id(c) in keep]


_GENERATED_NAME = re.compile(r"case[\s_-]*summary|chronology|^bundle|skeleton|\bbrief\b", re.I)
_STATEMENT_FILE = re.compile(r"(?:^|\s)ws\d*[\s._-]|witness[\s_-]*statement", re.I)


def _source_files(ctx: Context) -> list[tuple[str, str, str]]:
    from onboarding.pipeline import client_letters as cl

    out = []
    ws = cc.signed_ws(ctx)
    if ws:
        out.append((ws.rsplit("/", 1)[-1], ws, ""))
    for f in cl.court_files_since(ctx, "0000-00-00"):
        name = str(f["name"])
        if _GENERATED_NAME.search(name) or (ws and _STATEMENT_FILE.search(name)):
            continue
        out.append((name, f["_path"], str(f.get("lastModifiedDateTime") or "")))
    return out


def source_parts(ctx: Context) -> list[tuple[str, str, str]]:
    from onboarding.pipeline import client_letters as cl

    key = "bundle_front_source_parts"
    cache = getattr(ctx, "_cache", None)
    if isinstance(cache, dict) and key in cache:
        return cache[key]
    parts = [(name, cl.pdf_text(cc.download(path)), modified) for name, path, modified in _source_files(ctx)]
    if isinstance(cache, dict):
        cache[key] = parts
    return parts


def fit_sources(parts: list[tuple[str, str, str]], limit: int) -> str:
    blocks = [f"--- {name} ---\n{text}" for name, text, _m in parts]
    if sum(len(b) for b in blocks) + 2 * max(len(blocks) - 1, 0) <= limit:
        return "\n\n".join(blocks)
    keep: dict[int, str] = {}
    room = limit
    undated = [n for n, (_a, _t, m) in enumerate(parts) if not m]
    dated = sorted((n for n in range(len(parts)) if parts[n][2]), key=lambda n: parts[n][2], reverse=True)
    for n in [*undated, *dated]:
        if room <= 0:
            break
        block = blocks[n][:room]
        keep[n] = block
        room -= len(block) + 2
    return "\n\n".join(keep[n] for n in sorted(keep))


def source_text(ctx: Context, limit: int | None = MAX_SOURCE_CHARS) -> str:
    parts = source_parts(ctx)
    if limit is None:
        return "\n\n".join(f"--- {name} ---\n{text}" for name, text, _m in parts)
    return fit_sources(parts, limit)


def ask_model(ctx: Context, facts: dict[str, Any], text: str) -> dict[str, Any]:
    import model_backend

    known = json.dumps({k: v for k, v in facts.items() if k != "codes"}, ensure_ascii=False)
    prompt = PROMPT.format(
        template=COURT_TEMPLATE.read_text(encoding="utf-8"),
        chronology_rules=CHRONOLOGY_TEMPLATE.read_text(encoding="utf-8")[:3000],
        known=known,
        sources=text,
    )
    data = _ask_role(model_backend.ROLE_CASE_SUMMARY, prompt)
    chronology_model = model_backend.model_for_role(model_backend.ROLE_CHRONOLOGY, backend="openrouter")
    if chronology_model != model_backend.model_for_role(model_backend.ROLE_CASE_SUMMARY, backend="openrouter"):
        data["chronology"] = _ask_role(model_backend.ROLE_CHRONOLOGY, prompt).get("chronology") or []
    return data


def _ask_role(role: str, prompt: str) -> dict[str, Any]:
    import model_backend

    answer = model_backend.run_model(role, prompt, backend="openrouter", timeout=180)
    if not answer.ok:
        if any(a.refusal or model_backend.is_cost_refusal_text(a.error) for a in answer.attempts) or model_backend.is_cost_refusal_text(answer.text):
            raise FrontMatterError(COST_LIMIT_MESSAGE)
        raise FrontMatterError("the model call failed")
    found = re.search(r"\{.*\}", str(answer.text or ""), re.S)
    raw = found.group(0) if found else str(answer.text or "")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        data = repair_cut_json(str(answer.text or ""))
        if data is None:
            raise FrontMatterError("the model's answer was not JSON") from exc
        data["_truncated"] = True
    if not isinstance(data, dict):
        raise FrontMatterError("the model's answer was not the expected shape")
    return data


def repair_cut_json(text: str) -> dict[str, Any] | None:
    start = str(text or "").find("{")
    if start < 0:
        return None
    body = text[start:]
    for end in range(len(body) - 1, 0, -1):
        if body[end] != "}":
            continue
        for closer in ("", "]}", "}]}"):
            try:
                data = json.loads(body[: end + 1] + closer)
            except ValueError:
                continue
            if isinstance(data, dict) and {"relationship", "applications", "background", "chronology"} & data.keys():
                return data
    return None


def _clean(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text.replace("—", ",").replace("–", "-") or TBC


def _scrub(ctx: Context, text: str) -> str:
    if not ctx.has_c8:
        return text
    for secret in (ctx.address, ctx.postcode, ctx.email):
        if secret and len(secret) > 3:
            text = re.sub(re.escape(secret), "[withheld: C8]", text, flags=re.I)
    return text


def _parse_date(value: str):
    import datetime as dt

    found = re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", value.strip())
    if not found:
        return None
    try:
        return dt.date(int(found.group(3)), int(found.group(2)), int(found.group(1)))
    except ValueError:
        return None


def _dotted(value: str) -> str:
    day = _parse_date(value)
    return f"{day:%d.%m.%Y}" if day else value


def _stated_partial(date: str, text: str) -> bool:
    found = re.fullmatch(r"(?:\d{1,2}\.)?(\d{4})", date.strip())
    return bool(found) and found.group(1) in text


_BORN = re.compile(r"\bborn\b", re.I)
_NOT_PROCEDURAL = re.compile(r"legal\s+(?:assistance|advice)|sought\s+(?:help|advice|assistance)|referr(?:al|ed)\s+to\s+(?:the\s+)?(?:firm|solicitor)", re.I)


def _fill_birth(rows: list[dict[str, str]], event: str, date: str) -> None:
    if date == TBC:
        return
    lowered = event.lower()
    for row in rows:
        if row["date"] == TBC and row["event"].endswith(" born") and row["event"][: -len(" born")].lower() in lowered:
            row["date"] = date
            return


_ORDER_TEXT = re.compile(r"\bfl\s*40[46]\s*[ab]?\b|\bit is ordered\b|\bthe court orders\b|\bordered on\b|\border made (?:by|on)\b", re.I)
_ORDER_FILE = re.compile(r"(?<![a-z])orders?(?![a-z])|fl\s*40[46]", re.I)
_NOTICE_FILE = re.compile(r"notice|proceeding", re.I)
_DECISION = re.compile(
    r"\b(?:court|judge)(?:\s+(?!listed\b)\w+){0,3}?\s+(?:did\s+not\s+(?:make|grant)|declined|refused|rejected|dismissed|granted|made)\b"
    r"|\bapplications?\b[^.]*\b(?:was|were)\s+(?:not\s+)?(?:granted|refused|declined|rejected|dismissed)\b"
    r"|^(?!.*\bapplication\b)[^.]*\borders?\b[^.]*\b(?:was|were)\s+(?:not\s+)?(?:made|granted|refused|declined)\b", re.I
)


def no_order_on_file(parts: list[tuple[str, str, str]]) -> bool:
    court = [(name, text) for name, text, modified in parts if modified]
    if not court or any(not text.strip() for _name, text in court):
        return False
    return not any((_ORDER_FILE.search(name.replace("_", " ")) and not _NOTICE_FILE.search(name)) or _ORDER_TEXT.search(text) for name, text in court)


def drop_decisions(text: str) -> str:
    return " ".join(s for s in re.split(r"(?<=[.;])\s+", str(text or "").strip()) if s and not _DECISION.search(s))


def without_unsupported_decisions(model: dict[str, Any], parts: list[tuple[str, str, str]]) -> tuple[dict[str, Any], list[str]]:
    if not no_order_on_file(parts):
        return model, []
    background = [b for b in (drop_decisions(p) for p in model.get("background") or []) if b]
    chronology = [r for r in model.get("chronology") or [] if not (isinstance(r, dict) and _DECISION.search(f"{r.get('event') or ''}. {r.get('outcome') or ''}"))]
    changed = background != [" ".join(str(p or "").split()) for p in model.get("background") or []] or len(chronology) != len(model.get("chronology") or [])
    kept = {**model, "background": background, "chronology": chronology}
    return kept, ["no order is on file, so a line saying what the court decided was left out"] if changed else []


def _event_key(event: str) -> str:
    words = re.sub(r"[^a-z0-9 ]", "", event.lower()).split()
    return " ".join(w for w in words if w not in ("the", "a", "an"))


_COURT_EVENT = re.compile(r"\b(?:order|court|judge|hearing|listed|adjourn\w*|direction\w*)\b", re.I)


def _first_sentence(text: str, limit: int = 200) -> str:
    first = re.split(r"(?<=[.;])\s+", str(text or "").strip(), maxsplit=1)[0]
    return first if len(first) <= limit else first[: limit - 1].rsplit(" ", 1)[0] + "…"


def chronology_rows(
    ctx: Context, facts: dict[str, Any], model_rows: list[dict[str, Any]], text: str, *, listed: dict[str, Any] | None = None
) -> tuple[list[dict[str, str]], list[str]]:
    from documents.form_fill_pipeline import _dates_in

    stated, _months = _dates_in(text)
    rows: list[dict[str, str]] = []
    unsupported: list[str] = []
    for event, dob in (("Applicant born", facts["applicant_dob"]), ("Respondent born", facts["respondent_dob"])):
        rows.append({"date": _dotted(dob) if dob else TBC, "event": event, "outcome": ""})
    for child in facts["children"]:
        rows.append({"date": _dotted(child["dob"]) if child["dob"] else TBC, "event": f"{child['name']} born", "outcome": ""})
    hearings = {}
    for h in hh.past(ctx):
        if not (str(h.get("hearing_type") or "").strip() or str(h.get("court") or "").strip()):
            continue
        day = hh.date_of(h)
        row = {"date": f"{day:%d.%m.%Y}" if day else TBC, "event": str(h.get("hearing_type") or "").strip() or "hearing", "outcome": TBC}
        rows.append(row)
        hearings[row["date"]] = row
    listed_day = hh.date_of(listed) if listed else None
    listed_date = f"{listed_day:%d.%m.%Y}" if listed_day else ""
    if listed_day and listed_date not in hearings:
        mode = str(listed.get("mode") or "").strip().lower()
        kind = str(listed.get("hearing_type") or "").strip() or "Hearing"
        rows.append({"date": listed_date, "event": f"{kind} listed{f' ({mode})' if mode else ''}", "outcome": ""})
    court_dates: set[str] = set()
    for item in model_rows or []:
        if not isinstance(item, dict):
            continue
        date = _clean(item.get("date"))
        event = _scrub(ctx, _clean(item.get("event")))
        outcome = _first_sentence(_scrub(ctx, " ".join(str(item.get("outcome") or "").split())))
        if _NOT_PROCEDURAL.search(event):
            continue
        day = _parse_date(date)
        date = _dotted(date)
        if not (_stated_partial(date, text) if day is None else (day.year, day.month, day.day) in stated):
            if date != TBC:
                unsupported.append(f'left out: the date given for "{event[:60]}" ({date}) is not stated in the papers')
            if not _BORN.search(event):
                continue
            date = TBC
        if _BORN.search(event):
            _fill_birth(rows, event, date)
            continue
        if listed_date and date == listed_date and date not in hearings:
            continue
        if date in hearings and outcome and hearings[date]["outcome"] == TBC:
            hearings[date]["outcome"] = outcome
            continue
        if _COURT_EVENT.search(event) and date != TBC:
            if date in court_dates or date in hearings:
                continue
            court_dates.add(date)
        rows.append({"date": date, "event": event, "outcome": outcome})
    seen: set[tuple[str, str]] = set()
    unique = []
    for row in rows:
        key = (row["date"], _event_key(row["event"]))
        if key not in seen:
            seen.add(key)
            unique.append(row)
    rows = unique
    flagged = unsupported + [f"{r['event']}: date TBC" for r in rows if r["date"] == TBC]
    flagged += [f"{r['event']} on {r['date']}: outcome TBC" for r in rows if r["outcome"] == TBC]

    def order(r: dict[str, str]):
        day = _parse_date(r["date"])
        if day is None:
            part = re.fullmatch(r"(?:(\d{1,2})\.)?(\d{4})", r["date"].strip())
            if part:
                return (False, f"{int(part.group(2)):04d}-{int(part.group(1) or 1):02d}-00")
        return (day is None, day.isoformat() if day else "")

    return sorted(rows, key=order), flagged




def case_numbers(ctx: Context | None, hearing: dict[str, Any]) -> list[str]:
    refs = [str(hearing.get("case_ref") or "").strip()]
    day = hh.date_of(hearing)
    if ctx is not None and day:
        try:
            refs += [str(h.get("case_ref") or "").strip() for h in hh.all_hearings(ctx)
                     if hh.date_of(h) == day and str(h.get("status") or "").lower() != "cancelled"]
        except Exception:
            pass
    unique = list(dict.fromkeys(r.upper() for r in refs if r))
    ordered = sorted(unique, key=lambda r: (0 if re.match(r"^[A-Z]{2}\d{2}F", r) else 1, r))
    return cc.with_consolidated(ctx, ordered) if ctx is not None and ordered else ordered


def _case_number(ctx: Context | None, hearing: dict[str, Any]) -> str:
    numbers = case_numbers(ctx, hearing)
    if numbers or ctx is None:
        return " / ".join(numbers)
    try:
        return cc.court_case_number(ctx) or ""
    except Exception:
        return ""


def _run(paragraph, text: str, *, bold: bool = False, underline: bool = False):
    run = paragraph.add_run(text)
    run.bold, run.underline = bold, underline
    return run


def _para(doc, text: str = "", *, align=None, bold: bool = False, underline: bool = False, indent_cm: float = 0.0, after: float = 6.0, before: float = 0.0):
    from docx.shared import Cm, Pt

    p = doc.add_paragraph()
    p.alignment = align
    p.paragraph_format.left_indent = Cm(indent_cm)
    p.paragraph_format.space_after = Pt(after)
    p.paragraph_format.space_before = Pt(before)
    if text:
        _run(p, text, bold=bold, underline=underline)
    return p


def _doc_with_heading(ctx: Context | None, facts: dict[str, Any], hearing: dict[str, Any], title: str):
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Cm, Mm, Pt
    from documents.court_heading import build_court_heading

    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.top_margin, section.bottom_margin = Cm(2.54), Cm(1.75)
    normal = doc.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(12)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "Arial")
    court = str(hearing.get("court") or "").strip() or TBC
    parties = [(facts["applicant"], "Applicant")] + ([(facts["respondent"], "Respondent")] if facts["respondent"] else [])
    build_court_heading(
        doc,
        court=court,
        case_no=_case_number(ctx, hearing),
        order_codes=facts["codes"],
        minors=[c["name"] for c in facts["children"]],
        parties=parties,
        title=title,
        margins_cm=(2.0, 2.03),
    )
    return doc


def _bytes(doc) -> bytes:
    out = io.BytesIO()
    doc_properties.stamp(doc, created=True)
    doc.save(out)
    return out.getvalue()


def _hearing_day(hearing: dict[str, Any]) -> str:
    day = hh.date_of(hearing)
    return f"{day:%d.%m.%Y}" if day else hh.long_date(hearing)


def _sign_off(doc, capacity: str = "Solicitors for the Applicant") -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH as AL

    import firm_profile

    p = _para(doc, "", align=AL.RIGHT, before=10, after=0)
    _run(p, f"{firm_profile.load_profile().firm_name}\n{capacity}", bold=True)
    _para(doc, f"{hh.london_today():%d.%m.%Y}", align=AL.RIGHT, bold=True, after=0)


def _numbered(doc, number: int, text: str) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH as AL
    from docx.shared import Cm

    p = _para(doc, "", align=AL.JUSTIFY, after=6)
    p.paragraph_format.left_indent = Cm(0.75)
    p.paragraph_format.first_line_indent = Cm(-0.75)
    _run(p, f"{number}.\t", bold=True)
    _run(p, text)


def _age_at(dob: str, hearing: dict[str, Any]) -> int | None:
    from child_age import age_on

    born = _parse_date(str(dob))
    return age_on(born.isoformat(), hh.date_of(hearing)) if born else None


def case_summary_docx(ctx: Context, facts: dict[str, Any], hearing: dict[str, Any], model: dict[str, Any]) -> bytes:
    from docx.enum.text import WD_ALIGN_PARAGRAPH as AL

    import firm_profile

    doc = _doc_with_heading(ctx, facts, hearing, f"Case Summary for {_hearing_day(hearing)}")
    number = 0

    def head(text: str) -> None:
        _para(doc, text, align=AL.LEFT, bold=True, underline=True, indent_cm=0.5, before=4, after=4)

    def line(text: str) -> None:
        nonlocal number
        number += 1
        _numbered(doc, number, text)

    head("The Parties")
    age = _age_at(facts.get("applicant_dob") or "", hearing)
    minor = f", aged {age}" if age is not None and age < 18 else ""
    line(f"The Applicant is {facts['applicant']}{minor}, represented by {firm_profile.load_profile().firm_name}.")
    line(f"The Respondent is {facts['respondent'] or TBC}.")
    if cc.needs_c100(facts["codes"]):
        head("The Children")
        for child in facts["children"] or [{"name": TBC, "dob": ""}]:
            line(f"{child['name']} (born {_dotted(child['dob']) if child['dob'] else TBC}).")
    head("Background")
    relationship = _scrub(ctx, _clean(model.get("relationship"))).rstrip(". ")
    if relationship and relationship != TBC:
        line(f"{relationship}.")
    elif relationship == TBC:
        line(TBC)
    applications = _distinct([_scrub(ctx, _clean(a)).rstrip(". ") for a in model.get("applications") or []]) or [f"the Applicant applies for a {facts['orders']}"]
    for text in applications:
        line(f"{text[0].upper() + text[1:]}." if text != TBC else TBC)
    paragraphs = [_scrub(ctx, _clean(p)) for p in model.get("background") or []]
    listed_children = facts["children"] if cc.needs_c100(facts["codes"]) else []
    paragraphs = [p for p in paragraphs if not _repeats(p, applications, listed_children)] or [TBC]
    day = hh.date_of(hearing)
    when = f"{day:%A} {hh.long_date(hearing)}" if day else hh.long_date(hearing)
    listed = f"The matter is now listed for {str(hearing.get('hearing_type') or 'hearing').strip().lower()} on {when}."
    if not any(hh.long_date(hearing) in p for p in paragraphs):
        paragraphs[-1] = listed if paragraphs[-1] == TBC else f"{paragraphs[-1].rstrip()} {listed}"
    for para in paragraphs:
        line(para)
    _sign_off(doc)
    return _bytes(doc)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", str(text or "").lower()) if len(w) > 2}


def _alike(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= 0.7


def _distinct(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        if line and not any(_alike(line, kept) for kept in out):
            out.append(line)
    return out


def _repeats(paragraph: str, applications: list[str], children: list[dict[str, str]]) -> bool:
    if any(_alike(paragraph, a) for a in applications):
        return True
    return sum(1 for c in children if _named_in(c["name"], paragraph)) >= max(1, len(children))


def _event_sentence(event: str, outcome: str) -> str:
    event = " ".join(str(event or "").split()).rstrip(". ")
    born = re.fullmatch(r"(Applicant|Respondent) born", event, re.I)
    if born:
        event = f"The {born.group(1).title()} was born"
    elif re.fullmatch(r".+ born", event) and not event.lower().startswith("the "):
        event = event[: -len(" born")] + " was born"
    outcome = " ".join(str(outcome or "").split()).rstrip(". ")
    return f"{event}. {outcome}." if outcome else f"{event}."


def _page_x_of_y(doc) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH as AL
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    footer = doc.sections[0].footer.paragraphs[0]
    footer.alignment = AL.RIGHT

    def field(code: str) -> None:
        simple = OxmlElement("w:fldSimple")
        simple.set(qn("w:instr"), code)
        run = OxmlElement("w:r")
        text = OxmlElement("w:t")
        text.text = "1"
        run.append(text)
        simple.append(run)
        footer._p.append(simple)

    footer.add_run("Page ")
    field("PAGE")
    footer.add_run(" of ")
    field("NUMPAGES")


def chronology_docx(ctx: Context, facts: dict[str, Any], hearing: dict[str, Any], rows: list[dict[str, str]]) -> bytes:
    from docx.enum.text import WD_ALIGN_PARAGRAPH as AL
    from docx.shared import Cm

    doc = _doc_with_heading(ctx, facts, hearing, f"Chronology for {_hearing_day(hearing)}")
    for row in rows:
        p = _para(doc, "", align=AL.LEFT, after=8)
        p.paragraph_format.left_indent = Cm(3.0)
        p.paragraph_format.first_line_indent = Cm(-3.0)
        p.paragraph_format.tab_stops.add_tab_stop(Cm(3.0))
        _run(p, row["date"] + "\t")
        _run(p, _event_sentence(row["event"], row["outcome"]))
    _sign_off(doc)
    _page_x_of_y(doc)
    return _bytes(doc)


def tbc_items(*texts: str) -> int:
    return sum(len(re.findall(r"\bTBC\b", t)) for t in texts)


def make(ctx: Context, hearing: dict[str, Any], folder: str, token: str) -> dict[str, Any]:
    summary_name, chronology_name = file_names(ctx, hearing)
    there = [n.lower() for n in cc.files_in(ctx, folder) if n.lower().endswith(".pdf")]
    want = [name for name, word in ((summary_name, "case summary"), (chronology_name, "chronology")) if not any(word in n for n in there)]
    if not want:
        return {"made": [], "flagged": []}
    facts = record_facts(ctx)
    full_text = source_text(ctx, limit=None)
    text = source_text(ctx, limit=MAX_SOURCE_CHARS)
    if not text.strip():
        raise FrontMatterError("there is no signed statement or court document on file to work from")
    facts["children"] = check_children(facts["children"], full_text)
    model = ask_model(ctx, facts, text)
    model, dropped = without_unsupported_decisions(model, source_parts(ctx))
    rows, flagged = chronology_rows(ctx, facts, model.get("chronology") or [], full_text, listed=hearing)
    flagged = dropped + flagged
    if model.get("_truncated"):
        flagged.insert(0, "the model's reply was cut short, so the chronology may be missing its later rows: check it against the papers")
    made: list[str] = []
    docs = {
        summary_name: case_summary_docx(ctx, facts, hearing, model),
        chronology_name: chronology_docx(ctx, facts, hearing, rows),
    }
    for name in want:
        if cc.upload_new(docs[name], f"{folder}/{name}.docx", token) == "created":
            made.append(f"{name}.docx")
        if cc.upload_new(cc.pdf_of(f"{folder}/{name}.docx", token), f"{folder}/{name}.pdf", token) == "created":
            made.append(f"{name}.pdf")
    from documents.placeholder_check import attachment_text

    count = tbc_items(*(attachment_text(f"{n}.docx", docs[n]) for n in want))
    if count:
        flagged.insert(0, f"{count} item(s) marked TBC in the case summary and chronology")
    return {"made": made, "flagged": flagged}
