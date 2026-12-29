from __future__ import annotations

import json
import re
from typing import Any

from onboarding.pipeline import Context
from onboarding.pipeline import bundle_front as bf
from onboarding.pipeline import hearings as hh

TBC = "TBC"


class BriefError(Exception):
    pass


SHAPE = {
    "opposing_representation": "who represents the Respondent, as the papers state it, else \"\"",
    "type_of_hearing": "the kind of hearing this is (for example Return Hearing, First Hearing Dispute Resolution Appointment), else \"\"",
    "orders_made": ["one sentence per order the court has made, oldest first: the order, the date made, the judge or court if stated, and any return date or expiry"],
    "hearing_listed": "one sentence: the hearing the court has listed that this brief is for, as the court's papers describe it, else \"\"",
    "key_points": [{"heading": "optional short heading, e.g. Respondent's position", "text": "a short paragraph", "items": ["optional sub-points"]}],
    "ask": "ONE sentence: what counsel is asked to do at this hearing",
}

PROMPT = """You are preparing the content of a solicitor's brief to counsel in a family case in England and Wales.
Answer with ONE JSON object and nothing else, in this shape:
{shape}

Rules:
- Use only what the sources below state. Never invent a date, order, name, number or position. Leave a field "" (or []) when the sources do not give it.
- orders_made: every order the court has made in this case, taken from THE COURT'S ORDERS ON FILE only. [] only when no order has been made.
- hearing_listed: the hearing this brief is for (it is given under THE HEARING). Use the court's papers for how it is listed.
- key_points: the client's case for counsel in time order, earliest first: the application and what it seeks, the history the statement describes (similar incidents merged into categories, with dates, police action, bail and crime reference numbers where stated), and the Respondent's position where the papers give it. Do not repeat orders_made or hearing_listed in key_points.
- Do not state whether papers have been served. Do not say when counsel should attend. No advocacy, merits assessment or speculation.
- ask: one sentence. No fallback or alternative asks.
- Never write working notes: no validation, rationale, source list, paragraph numbers or comment on your own answer.
- Never repeat the client's address, telephone number or email in key_points.

KNOWN FACTS (from the firm's record; use as given):
{known}

THE HEARING (from the firm's hearing calendar):
{hearing}

THE COURT'S ORDERS ON FILE:
{orders}

THE REFERRAL:
{referral}

THE CLIENT'S SIGNED WITNESS STATEMENT:
{statement}
"""

_ORDER_FILE_RE = re.compile(r"\border\b", re.I)
_NOT_ORDER_FILE_RE = re.compile(r"\b(?:notice|application|draft)\b", re.I)
_NOTE_RE = re.compile(r"^\s*(?:validation|validate|rationale|sources?|note|notes|cross[- ]?referenc\w*|paragraphs? cited|citations?)\b", re.I)
_PARA_CITE_RE = re.compile(r"\s*\((?:see\s+)?(?:ws|witness statement|statement)?,?\s*(?:paras?|paragraphs?)\.?\s*[\d,\s\-–and]+\)", re.I)


def _is_order_file(name: str) -> bool:
    words = " ".join(re.sub(r"[^a-z0-9]+", " ", str(name or "").lower().rsplit(".", 1)[0]).split())
    return bool(_ORDER_FILE_RE.search(words)) and not _NOT_ORDER_FILE_RE.search(words)


def gather(ctx: Context, client_name: str, folder: Any, hearing: dict[str, Any]) -> dict[str, Any]:
    from agents.ccl_pipeline import gather_client_facts
    from onboarding.pipeline import client_letters as cl

    facts = bf.record_facts(ctx)
    files = cl.court_files_since(ctx, "0000-00-00")
    orders_text = cl.source_text(files) if files else ""
    if files and not orders_text.strip():
        raise BriefError("the court's papers on file could not be read (no text came out of them)")
    paper = gather_client_facts(client_name, folder)
    referral, statement = str(paper.get("referral_body_text") or ""), str(paper.get("ws_text") or "")
    if not referral.strip() and not statement.strip():
        raise BriefError("neither the referral nor the signed witness statement could be read")
    facts["children"] = bf.check_children(facts["children"], f"{orders_text}\n{statement}")
    return {
        "facts": facts,
        "hearing": hearing,
        "orders_text": orders_text,
        "order_files": [str(f.get("name") or "") for f in files if _is_order_file(str(f.get("name") or ""))],
        "referral": referral,
        "statement": statement,
    }


def _hearing_lines(hearing: dict[str, Any]) -> str:
    fields = (("hearing_date", "Date"), ("hearing_time", "Time"), ("hearing_type", "Type"), ("court", "Court"), ("case_ref", "Case number"))
    lines = [f"{label}: {str(hearing.get(key) or '').strip()[:200]}" for key, label in fields if str(hearing.get(key) or "").strip()]
    return "\n".join(lines) or "(not recorded)"


def ask_model(material: dict[str, Any]) -> dict[str, Any]:
    import model_backend

    facts = material["facts"]
    known = json.dumps({k: v for k, v in facts.items() if k != "codes"}, ensure_ascii=False)
    prompt = PROMPT.format(
        shape=json.dumps(SHAPE, ensure_ascii=False, indent=1),
        known=known,
        hearing=_hearing_lines(material["hearing"]),
        orders=material["orders_text"][:20000] or "(none on file)",
        referral=material["referral"][:6000] or "(none)",
        statement=material["statement"][:14000] or "(none)",
    )
    try:
        return bf._ask_role(model_backend.ROLE_BRIEF_TO_COUNSEL, prompt)
    except bf.FrontMatterError as exc:
        raise BriefError(str(exc)) from exc


def _clean_text(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text or _NOTE_RE.match(text):
        return ""
    return _PARA_CITE_RE.sub("", text).strip()


def content(material: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
    orders = [s for s in (_clean_text(o) for o in answer.get("orders_made") or []) if s]
    if material["order_files"] and not orders:
        raise BriefError(
            f"the court's orders are on file ({', '.join(material['order_files'][:3])}) but none could be read from them"
        )
    points = []
    for point in answer.get("key_points") or []:
        if not isinstance(point, dict):
            point = {"text": point}
        text = _clean_text(point.get("text"))
        heading = _clean_text(point.get("heading"))
        items = [s for s in (_clean_text(i) for i in point.get("items") or []) if s]
        if text or items:
            points.append({"heading": heading, "text": text, "items": items})
    if not points:
        raise BriefError("the papers gave no key points for counsel")
    ask = _clean_text(answer.get("ask"))
    return {
        "orders_made": orders,
        "hearing_listed": _clean_text(answer.get("hearing_listed")),
        "key_points": points,
        "ask": ask,
        "opposing_representation": _clean_text(answer.get("opposing_representation")),
        "type_of_hearing": _clean_text(answer.get("type_of_hearing")),
    }


def public_funding(matter_id: str) -> str:
    try:
        from clientdb_sql import get_client_by_matter_id

        status = str((get_client_by_matter_id(matter_id) or {}).get("legal_aid_tracker_status") or "").strip().lower()
    except Exception:
        return TBC
    return "Legal Aid" if status in {"complete", "pending"} else TBC


def _when(hearing: dict[str, Any]) -> str:
    day = hh.long_date(hearing) if hh.date_of(hearing) else ""
    time = str(hearing.get("hearing_time") or "").strip()
    if not day:
        return TBC
    return f"{day} at {time}" if time else f"{day} (time TBC)"


def _counsel(hearing: dict[str, Any]) -> str:
    name = str(hearing.get("counsel") or "").strip()
    chambers = str(hearing.get("chambers") or "").strip()
    if not name:
        return TBC
    return f"{name}, {chambers}" if chambers else name


def brief_docx(ctx: Context, material: dict[str, Any], body: dict[str, Any], *, phone: str = "", funding: str = TBC) -> bytes:
    import firm_profile
    from documents.court_heading import court_place

    facts, hearing = material["facts"], material["hearing"]
    profile = firm_profile.load_profile()
    doc = bf._doc_with_heading(ctx, facts, hearing, f"Brief to Counsel for {bf._hearing_day(hearing)}")
    court = str(hearing.get("court") or "").strip()
    labels = [
        ("Solicitor", profile.firm_name),
        ("Instructing Solicitor", f"{profile.statement_of_truth_signer} [{profile.legal_rep_email}]"),
        ("Public Funding", funding),
        ("Court", f"The Family Court at {court_place(court)}" if court else TBC),
        ("Date/Time of Hearing", _when(hearing)),
        ("Type of Hearing", str(hearing.get("hearing_type") or "").strip() or body["type_of_hearing"] or TBC),
        ("Matter", facts.get("orders") or TBC),
        ("Opposing Representation", body["opposing_representation"] or TBC),
        ("Counsel", _counsel(hearing)),
    ]
    for label, value in labels:
        p = bf._para(doc, after=2)
        bf._run(p, f"{label}:", bold=True)
        bf._run(p, f" {value}")
    bf._para(doc, f"Counsel is instructed to represent the Applicant, {facts['applicant']}, at the above hearing.", before=10)
    bf._para(doc, "Key Points for Counsel:", bold=True, underline=True, before=6)
    first, rest = body["key_points"][0], body["key_points"][1:]
    _point(doc, first)
    for sentence in body["orders_made"]:
        bf._para(doc, sentence)
    if body["hearing_listed"]:
        bf._para(doc, body["hearing_listed"])
    for point in rest:
        _point(doc, point)
    if body["ask"]:
        bf._para(doc, "Counsel is asked to:", before=6)
        bf._numbered(doc, 1, body["ask"])
    if phone.strip():
        p = bf._para(doc, "Should Counsel require any clarification or additional instructions, the Applicant may be contacted directly on ", before=6)
        bf._run(p, phone.strip(), bold=True)
        bf._run(p, ".", bold=True)
    bf._sign_off(doc, capacity="For the Applicant")
    return bf._bytes(doc)


def _point(doc, point: dict[str, Any]) -> None:
    if point["heading"]:
        bf._para(doc, point["heading"], bold=True, before=4, after=2)
    if point["text"]:
        bf._para(doc, point["text"])
    for number, item in enumerate(point["items"], start=1):
        bf._numbered(doc, number, item)


def make(ctx: Context, client_name: str, folder: Any, hearing: dict[str, Any], *, phone: str = "") -> bytes:
    material = gather(ctx, client_name, folder, hearing)
    body = content(material, ask_model(material))
    return brief_docx(ctx, material, body, phone=phone, funding=public_funding(ctx.matter_id))
