from __future__ import annotations

import dataclasses

import io
import json
import re
import tempfile
from pathlib import Path
from typing import Any

from onboarding.pipeline import REPO_ROOT_DIR, Context
from onboarding.pipeline import court_common as cc
from hearing_calendar import hearing_dates
from london_time import london_today
import firm_pack

LETTERS_DIR = firm_pack.path("templates", "Client Care Letter Template")
TEMPLATES = {
    "court-outcome": (LETTERS_DIR / "Client Care Letter - Court Outcome.docx", LETTERS_DIR / "Filling Matrix - Court Outcome Letter.md"),
    "closing": (LETTERS_DIR / "Client Care Letter - Closing.docx", LETTERS_DIR / "Filling Matrix - Closing Letter.md"),
}
NO_OUTCOME = "NO_OUTCOME"
MAX_FILE_CHARS = 7000
MAX_SOURCE_CHARS = 45000

PROMPT = """You write the narrative paragraphs of a solicitor's {kind} letter to their own client, in British English.

Follow the filling matrix below exactly (its Drafting Conversion and Narrative rules sections).
Use ONLY facts stated in the court documents given. Never invent a date, an order, a hearing or an outcome.
Write to the client as "you" throughout. Never refer to the client by name or in the third person.
Today is {today}. An order or a period whose end date is before today is over: say it was in force until that date, never that it is in force.
An order whose end date is after today is still in force: say it is in force until that date, never that it was.
Never say that anything is enclosed or attached.
Never call what the client told us alleged, and never describe the abuse: the client knows it.
No em dashes. No bracketed notes, no "TBC", no "to be confirmed".
If the court documents do not show {needed}, answer exactly: {no_outcome}

Answer with JSON only: {{"paragraphs": ["...", "..."]}}

FILLING MATRIX:
{matrix}

CLIENT: {client}
ORDERS ASKED FOR: {orders}
{about}

COURT DOCUMENTS ON FILE:
{sources}
"""


def pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader

        return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)
    except Exception:
        return ""


MAX_SCAN_PAGES = 8


def order_text(data: bytes) -> str:
    if data[:2] == b"PK":
        try:
            from docx import Document

            return "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
        except Exception:
            return ""
    try:
        from document_ocr import read_pdf_text_with_ocr_fallback

        return read_pdf_text_with_ocr_fallback(data, max_pages=MAX_SCAN_PAGES)[0]
    except Exception:
        return pdf_text(data)


_FROM_COURT_RE = re.compile(r"\b(?:orders?|notices?|directions?|sealed|judge?ments?)\b")
_NOT_FROM_COURT_RE = re.compile(
    r"\b(?:bundles?|cover|fee notes?|invoices?|briefs?|summary|summaries|chronolog(?:y|ies)|attendance|an|drafts?|"
    r"statements?|applications?|notice of acting|skeleton)\b"
)


def from_court_by_name(name: str) -> bool:
    words = " ".join(re.sub(r"[^a-z0-9]+", " ", str(name or "").lower().rsplit(".", 1)[0]).split())
    return bool(_FROM_COURT_RE.search(words)) and not _NOT_FROM_COURT_RE.search(words)


def court_files_since(ctx: Context, since: str) -> list[dict[str, Any]]:
    out = []
    folders = [(path, False) for path in cc.court_orders_folders(ctx)]
    for name in cc.folder_names(ctx):
        if cc.kind_of(name).kind == "hearing":
            current = bool(re.match(r"^\d{4}-\d{2}-\d{2} hearing\b", name, re.I)) or hearing_dates.year_first_start(name) is not None or hearing_dates.label_start(name) is not None
            folders.append((f"{ctx.folder_path}/{name}", not current))
    for folder, court_names_only in folders:
        for item in cc.listing(ctx, folder) or []:
            name = str(item.get("name") or "")
            low = name.lower()
            if "file" not in item or not low.endswith(".pdf") or cc.is_c8(name) or " email-" in low or low.startswith("sos ") or low.startswith("bundle"):
                continue
            if court_names_only and not from_court_by_name(name):
                continue
            if str(item.get("lastModifiedDateTime") or "")[:10] >= since:
                out.append({**item, "_path": f"{folder}/{name}"})
    return sorted(out, key=lambda i: str(i.get("lastModifiedDateTime") or ""))


_OUR_OWN_PAPER_RE = re.compile(
    r"\b(?:applications?|fl40[13]|fl41[56]|c100|c1a|witness statements?|w s|ws|statements? of service|drafts?|bundles?|"
    r"skeleton|position statements?|case summar(?:y|ies)|chronolog(?:y|ies)|briefs?|backsheet|booking|counsel booked|"
    r"counsel confirmed|ack(?:b|nowledge?ment)?|client information letter|applicants? s? ?statement|statement applicant|travel expenses|"
    r"fl435|ex74[01]|privacy (?:notice|letter)|special measures|annex|guidance|miam)\b"
)


_HEARING_RECORD_RE = re.compile(r"\battendance note\b|\bcourt attendance\b|\bapproved\b.*\border\b|\border\b.*\bapproved\b")


def hearing_records(ctx: Context) -> list[dict[str, Any]]:
    out = []
    for name in cc.folder_names(ctx):
        if cc.kind_of(name).kind != "hearing":
            continue
        for item in cc.listing(ctx, f"{ctx.folder_path}/{name}") or []:
            words = " ".join(re.sub(r"[^a-z0-9]+", " ", str(item.get("name") or "").lower()).split())
            if "file" in item and words.endswith("docx") and _HEARING_RECORD_RE.search(words):
                out.append({**item, "_path": f"{ctx.folder_path}/{name}/{item['name']}"})
    return sorted(out, key=lambda i: str(i.get("lastModifiedDateTime") or ""))


def our_own_paper(name: str) -> bool:
    words = " ".join(re.sub(r"[^a-z0-9]+", " ", str(name or "").lower().rsplit(".", 1)[0]).split())
    return bool(_OUR_OWN_PAPER_RE.search(words))


def source_text(files: list[dict[str, Any]], read=None) -> str:
    read = read or (lambda f: order_text(cc.download(f["_path"])))
    courts = [f for f in files if not our_own_paper(str(f.get("name") or ""))]
    kept: list[tuple[str, str]] = []
    seen: set[str] = set()
    room = MAX_SOURCE_CHARS
    for f in reversed(courts or files):
        text = " ".join(str(read(f) or "").split())
        key = text[:2000]
        if not text or key in seen:
            continue
        seen.add(key)
        block = f"--- {f['name']} ---\n{text[:MAX_FILE_CHARS]}"
        if len(block) > room:
            break
        room -= len(block) + 2
        kept.append((str(f.get("name") or ""), block))
    return "\n\n".join(block for _name, block in reversed(kept))


def _long_today() -> str:
    from onboarding.pipeline import hearings as hh

    day = hh.london_today()
    return f"{day.day} {day.strftime('%B %Y')}"


def _paragraphs_in(text: str) -> list[str] | None:
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(text or "").strip(), flags=re.I)
    found = re.search(r"\{.*\}", body, re.S)
    try:
        listed = json.loads(found.group(0) if found else body)["paragraphs"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(listed, list):
        return None
    return [str(p).strip() for p in listed if str(p).strip()]


def draft_paragraphs(ctx: Context, kind: str, *, about: str, needed: str, files: list[dict[str, Any]]) -> list[str] | None:
    import model_backend

    sources = source_text(files)
    if not sources:
        return None
    prompt = PROMPT.format(
        kind=kind.replace("-", " "),
        needed=needed,
        no_outcome=NO_OUTCOME,
        matrix=TEMPLATES[kind][1].read_text(encoding="utf-8")[:8000],
        client=ctx.client_name,
        today=_long_today(),
        orders=cc.order_phrase(cc.order_codes(ctx)),
        about=about,
        sources=sources,
    )
    paragraphs: list[str] | None = None
    for attempt in (1, 2):
        answer = model_backend.run_model(model_backend.ROLE_CLIENT_LETTER, prompt, backend="openrouter", timeout=120)
        if not answer.ok:
            raise RuntimeError("the model call failed")
        text = str(answer.text or "").strip()
        if NO_OUTCOME in text:
            return None
        paragraphs = _paragraphs_in(text)
        if paragraphs is not None:
            break
        prompt += "\n\nYour last answer was not valid JSON. Answer with the JSON object only, nothing before or after it."
    if paragraphs is None:
        raise RuntimeError("the model's answer was not in the expected shape")
    if not paragraphs:
        return None
    if any(_UNSURE_RE.search(p) for p in paragraphs):
        return None
    return without_enclosures([p.replace("—", ",").replace("–", "-") for p in paragraphs])


_UNSURE_RE = re.compile(r"not confirmed on (?:this|the|our|your) file|to be checked|before this letter is sent|not (?:shown|stated|recorded) (?:in|on) the (?:documents|file)", re.I)


_ENCLOSED_RE = re.compile(r"\b(?:enclosed?|enclosing|attached|attach|accompan(?:y|ies|ied))\b", re.I)


def without_enclosures(paragraphs: list[str]) -> list[str]:
    kept = []
    for paragraph in paragraphs:
        sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", paragraph)
        text = " ".join(s for s in sentences if not (_ENCLOSED_RE.search(s) and re.search(r"\b(?:copy|order|letter|records)\b", s, re.I)))
        if text.strip():
            kept.append(text.strip())
    return kept


_CASEFORGE_REF_RE = re.compile(r"\b(\d{6}/\d{2}[A-Z]{2,3})\b")
_OPENING_LETTER_RE = re.compile(r"client[\s-]*care.*opening|opening.*client[\s-]*care", re.I)
_POSTCODE_RE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", re.I)


def details_from_letter(docx: bytes, client_name: str) -> tuple[str, str]:
    try:
        from docx import Document

        lines = [p.text.strip() for p in Document(io.BytesIO(docx)).paragraphs[:20]]
    except Exception:
        return "", ""
    wanted = " ".join(str(client_name or "").lower().split())
    if not wanted or not lines or " ".join(lines[0].lower().split()) != wanted:
        return "", ""
    email_at = next((i for i, t in enumerate(lines) if t.lower().startswith("email:")), None)
    block = [t for t in lines[1:email_at] if t] if email_at else []
    address = ", ".join(block)
    if "{{" in address or "ClientAddress" in address or not _POSTCODE_RE.search(address) or len(block) < 2:
        address = ""
    found = next((_CASEFORGE_REF_RE.search(t) for t in lines if "our ref" in t.lower() and _CASEFORGE_REF_RE.search(t)), None)
    return address, (found.group(1) if found else "")


def email_from_letter(docx: bytes, client_name: str) -> str:
    try:
        from docx import Document

        lines = [p.text.strip() for p in Document(io.BytesIO(docx)).paragraphs[:20]]
    except Exception:
        return ""
    if not lines or " ".join(lines[0].lower().split()) != " ".join(str(client_name or "").lower().split()) or not client_name:
        return ""
    line = next((t for t in lines if t.lower().startswith("email:")), "")
    found = re.search(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+", line)
    return found.group(0) if found else ""


def _reference_held_by_another(reference: str, matter_id: str) -> str:
    try:
        import clientdb_sql

        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT matter_id FROM dbo.matters WHERE UPPER(company_reference) = ? AND matter_id <> ?", (reference.upper(), int(matter_id)))
            row = cur.fetchone()
        return str(row[0]) if row else ""
    except Exception:
        return ""


def with_file_details(ctx: Context) -> tuple[Context, list[str]]:
    import dataclasses

    need_address, need_ref = not str(ctx.address or "").strip(), not str(ctx.company_reference or "").strip()
    need_email = not str(ctx.email or "").strip()
    if not (need_address or need_ref or need_email) or not ctx.folder_path:
        return ctx, []
    address, ref, email, notes = "", "", "", []
    folders = [ctx.folder_path] + [f"{ctx.folder_path}/{n}" for n in cc.folder_names(ctx) if cc.kind_of(n).kind in ("lexcel_docs", "preliminary_docs")]
    for folder in folders:
        for name in cc.files_in(ctx, folder):
            if not name.lower().endswith(".docx") or not _OPENING_LETTER_RE.search(name):
                continue
            letter = cc.download(f"{folder}/{name}")
            got_address, got_ref = details_from_letter(letter, ctx.client_name)
            if need_email and not email and (got_email := email_from_letter(letter, ctx.client_name)):
                email = got_email
                notes.append(f"The email address was read from {name}: check it.")
            if need_address and not address and got_address:
                address = got_address
                notes.append(f"The address was read from {name}: check it.")
            if need_ref and not ref and got_ref:
                ref = got_ref
                notes.append(f"The firm's reference was read from {name}: check it.")
    prelims = [f"{ctx.folder_path}/{n}" for n in cc.folder_names(ctx) if cc.kind_of(n).kind == "preliminary_docs"]
    for folder in prelims:
        for name in cc.files_in(ctx, folder):
            low = name.lower()
            if need_address and not address and low.startswith("intro") and low.endswith(".pdf"):
                found = re.search(r"ADDRESS:\s*(?:W\s*/?\s*H\b[.:]?\s+)?([^\n<]+?)(?:\s+[A-Z][A-Z]+:|\n|$)", pdf_text(cc.download(f"{folder}/{name}")), re.I)
                if found and _POSTCODE_RE.search(found.group(1)):
                    address = found.group(1).strip().rstrip(",")
                    notes.append(f"The address was read from {name}: check it.")
            if need_email and not email and low.startswith("intro") and low.endswith(".pdf"):
                found = re.search(r"EMAIL:\s*(?:W\s*/\s*H\s+)?([\w.+'-]+@[\w-]+(?:\.[\w-]+)+)", pdf_text(cc.download(f"{folder}/{name}")).split("Respondent Info", 1)[0], re.I)
                if found and not re.search(r"referralpartner|examplefamilylaw", found.group(1), re.I):
                    email = found.group(1)
                    notes.append(f"The email address was read from {name}: check it.")
            if need_ref and not ref and "notice" in low and "acting" in low and low.endswith(".pdf"):
                found = _CASEFORGE_REF_RE.search(pdf_text(cc.download(f"{folder}/{name}")))
                if found:
                    ref = found.group(1)
                    notes.append(f"The firm's reference was read from {name}: check it.")
    if ref and (holder := _reference_held_by_another(ref, str(ctx.matter_id))):
        notes = [n for n in notes if "reference" not in n] + [f"The reference {ref} on the file belongs to matter {holder}, so it was not used."]
        ref = ""
    if not (address or ref or email):
        return ctx, []
    return dataclasses.replace(ctx, email=email or ctx.email, address=address or ctx.address, company_reference=ref or ctx.company_reference), notes


def not_ready(ctx: Context) -> str:
    missing = []
    if not str(ctx.address or "").strip():
        missing.append("the client's address")
    if not str(ctx.company_reference or "").strip():
        missing.append("the firm's reference")
    if not missing:
        return ""
    is_are = "is" if len(missing) == 1 else "are"
    return (
        f"Nothing was drafted: {' and '.join(missing)} {is_are} not on the client's record and could not be read from their file. "
        f"Add {'it' if len(missing) == 1 else 'them'} on the Client tab, then press Generate again."
    )


_WITHHELD_NOTE_RE = re.compile(r"^\s*(?:with[\s-]*h[eo]ld|w\s*/\s*h)\b[\s:,-]*", re.I)


def _sentence_case(line: str) -> str:
    text = str(line or "")
    if text != text.upper() or not re.search(r"[A-Z]{4}", text) or _POSTCODE_RE.fullmatch(text.strip()):
        return text
    return re.sub(r"[A-Z]+(?:'[A-Z]+)?", lambda m: m.group(0).capitalize(), text)


def letter_data(ctx: Context, title: str, paragraphs: list[str], *, on=None) -> dict[str, Any]:
    from documents.address_split import split_free_text_address
    from documents import letterhead

    address = _WITHHELD_NOTE_RE.sub("", ctx.address)
    if ctx.postcode and ctx.postcode.replace(" ", "").lower() not in address.replace(" ", "").lower():
        address = f"{address}, {ctx.postcode}" if address else ctx.postcode
    lines = [_sentence_case(line) for line in split_free_text_address(address)]
    return {
        "ClientName": ctx.client_name,
        "ClientAddressLine1": lines[0],
        "ClientAddressLine2": lines[1],
        "ClientAddressLine3": lines[2],
        "ClientAddressLine4": lines[3],
        "ClientEmail": ctx.email,
        "CurrentDate": letterhead.current_london_date(on),
        "InternalCaseReferenceNumber": ctx.company_reference,
        "ClientSalutation": letterhead.salutation_for_name(ctx.client_name),
        "EndOfMatterTitle": title,
        "ClosingNarrative": paragraphs,
    }


def make_letter(ctx: Context, kind: str, data: dict[str, Any], out_name: str, *, final_hearing_date=None, on=None) -> tuple[bytes, list[str]]:
    from documents import doc_properties
    from documents.ccl_post_process import post_process
    from documents.docx_template_fill import populate_docx_template
    from documents.flatten_word_doc import flatten_content_controls
    from documents.lint_letter import lint_file

    with tempfile.TemporaryDirectory(prefix="caseflow-letter-") as tmp:
        raw, final = Path(tmp) / "raw.docx", Path(tmp) / out_name
        populate_docx_template(TEMPLATES[kind][0], raw, data)
        flatten_content_controls(raw, final)
        post_process(final)
        doc_properties.stamp_file(final, when=doc_properties.moment_on(on), created=True)
        linted = lint_file(final, kind, final_hearing_date=final_hearing_date)
        errors = [f"{i.code}: {i.message}" for i in linted.issues if i.severity == "error"]
        return final.read_bytes(), errors


def arrival_from_reference(reference: str):
    import datetime as dt

    import field_shapes

    ref = str(reference or "").strip().upper()
    try:
        if field_shapes.looks_like_caseforge_company_reference(ref):
            return dt.date(2000 + int(ref[:2]), int(ref[2:4]), int(ref[4:6]))
    except ValueError:
        pass
    return None


def anchors_for(ctx: Context, kind: str, *, hearing=None) -> dict[str, Any]:
    import datetime as dt

    from billing import billing_items

    if kind == "opening":
        return {"arrival": arrival_from_reference(ctx.company_reference)}
    if kind == "court-outcome":
        return {"hearing": hearing}
    notes: list[dt.date] = []
    try:
        for item in billing_items.list_items(ctx.matter_id):
            if str(item.get("category") or "").startswith("attendance"):
                try:
                    notes.append(dt.date.fromisoformat(str(item.get("item_date") or "")[:10]))
                except ValueError:
                    continue
    except Exception:
        notes = []
    return {"hearing": hearing, "notes": notes}


def date_rule(ctx: Context, kind: str, *, hearing=None) -> dict[str, str]:
    from documents.letters import dating

    return dating.date_range(kind, london_today(), **anchors_for(ctx, kind, hearing=hearing))


def dated_for(ctx: Context, kind: str, *, hearing=None) -> tuple[Any, Any]:
    import datetime as dt

    from billing import billing_items
    from documents.letters import dating
    from onboarding.pipeline import PipelineError, letter_options

    today = london_today()
    if letter_options.current().dated_today:
        return today, None
    chosen = letter_options.current().letter_date
    if chosen is not None:
        try:
            on = dating.chosen_date(kind, chosen, today, **anchors_for(ctx, kind, hearing=hearing))
        except ValueError as exc:
            raise PipelineError(str(exc)) from exc
        anchor = hearing if kind == "court-outcome" else dating.closing_anchor(hearing, anchors_for(ctx, kind, hearing=hearing)["notes"])
        return on, anchor
    if kind == "court-outcome":
        on, _cap = dating.letter_date(kind, today, hearing=hearing)
        return on, hearing
    notes: list[dt.date] = []
    try:
        for item in billing_items.list_items(ctx.matter_id):
            if str(item.get("category") or "").startswith("attendance"):
                try:
                    notes.append(dt.date.fromisoformat(str(item.get("item_date") or "")[:10]))
                except ValueError:
                    continue
    except Exception:
        notes = []
    anchor = dating.closing_anchor(hearing, notes)
    on, _cap = dating.letter_date(kind, today, hearing=hearing, notes=notes)
    return on, anchor


def with_placeholders(ctx: Context) -> tuple[Context, list[str]]:
    notes: list[str] = []
    if not str(ctx.company_reference or "").strip():
        try:
            from vergil.crn import ensure_company_reference

            ref = ensure_company_reference({"matter_id": ctx.matter_id})
            notes.append(f"The firm's reference was not on the record, so {ref} was generated for it.")
        except Exception as exc:
            from onboarding.pipeline import PipelineError

            raise PipelineError("No letter was made: the client has no firm reference and one could not be generated. Put it on the Client tab, then press again.") from exc
        ctx = dataclasses.replace(ctx, company_reference=ref)
    if not str(ctx.address or "").strip():
        notes.append("The client's address is not on the record, so the letter has no address block.")
    return ctx, notes


def lexcel_folder(ctx: Context) -> str:
    import graph_files

    names = cc.folder_names(ctx)
    name = graph_files.folder_for_kind(names, "lexcel_docs", ctx.surname, f"Lexcel-Docs-{ctx.surname}")
    if name not in names:
        parent = cc.guarded_path(f"{ctx.folder_path}/{name}").rpartition("/")[0]
        graph_files.create_folder(parent, name, ctx.token())
    return f"{ctx.folder_path}/{name}"


def lexcel_files(ctx: Context) -> list[str]:
    return [n for f in cc.folder_names(ctx) if cc.kind_of(f, ctx.surname).kind == "lexcel_docs" for n in cc.files_in(ctx, f"{ctx.folder_path}/{f}")]


def save_pdf_beside(ctx: Context, word_path: str) -> str:
    import graph_files

    try:
        with tempfile.TemporaryDirectory(prefix="caseflow-pdf-") as tmp:
            local = Path(tmp) / (word_path.rsplit("/", 1)[-1].rsplit(".", 1)[0] + ".pdf")
            graph_files.convert_to_pdf(word_path, local, ctx.token())
            cc.upload_new_file(local, f"{word_path.rsplit('/', 1)[0]}/{local.name}", ctx.token())
    except Exception as exc:
        return f" The PDF was not made ({type(exc).__name__}): make it from the Word letter."
    return ""


def corrected(docx: bytes, changes: list[dict[str, Any]]) -> bytes:
    import copy

    from docx import Document
    from docx.text.paragraph import Paragraph
    from documents.docx_template_fill import replace_placeholder_in_runs

    doc = Document(io.BytesIO(docx))
    for change in changes:
        find, new = str(change.get("find") or ""), change.get("replace", "")
        hits = [p for p in doc.paragraphs if find and find in p.text]
        if len(hits) != 1 or hits[0].text.count(find) != 1:
            raise ValueError(f"these words are in the letter {sum(p.text.count(find) for p in hits) if find else 0} times, not once: {find[:80]!r}")
        items = list(new) if isinstance(new, list) and new else [str(new or "")]
        bold = [item.get("bold") if isinstance(item, dict) else None for item in items]
        first, *more = [str(item.get("text", "")) if isinstance(item, dict) else str(item) for item in items]
        paragraph = hits[0]
        if more and not paragraph.text.rstrip().endswith(find.rstrip()):
            raise ValueError(f"several paragraphs can only take the place of words that end theirs: {find[:80]!r}")
        twin = copy.deepcopy(paragraph._p)
        if not replace_placeholder_in_runs(paragraph.runs, find, first):
            raise ValueError(f"these words are not plain text in the letter: {find[:80]!r}")
        after = paragraph._p
        for text, strong in zip(more, bold[1:]):
            new_p = copy.deepcopy(twin)
            after.addnext(new_p)
            runs = Paragraph(new_p, paragraph._parent).runs
            runs[0].text = text
            for run in runs[1:]:
                run.text = ""
            if strong is not None:
                for run in runs:
                    run.bold = bool(strong)
            after = new_p
        if not paragraph.text.strip():
            paragraph._p.getparent().remove(paragraph._p)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


REGENERATE = "regenerate"


def regenerated_name(ctx: Context, name: str) -> str:
    import datetime as dt

    taken = {n.lower() for n in [*cc.files_in(ctx, ctx.folder_path), *lexcel_files(ctx)]}
    stem, dot, ext = name.rpartition(".")
    base = f"{stem or name} (regenerated {hearing_dates.short_date(london_today())})"
    candidate = f"{base}{dot}{ext}" if dot else base
    n = 2
    while candidate.lower() in taken:
        candidate = f"{base} {n}{dot}{ext}" if dot else f"{base} {n}"
        n += 1
    return candidate
