#!/usr/bin/env python3

from __future__ import annotations

import datetime as dt
import hashlib
import re
import sys
import tempfile
import urllib.error
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from docx import Document
from docx.oxml import OxmlElement
from docx.text.paragraph import Paragraph


REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from vergil_chat.vergil_chat_errors import user_safe_error

import firm_profile
import graph_files
from agwu import children as agwu_children
from onboarding import notice_of_acting
from agwu import client_rows as matter_helper
from documents.address_utils import normalise_postal_address_lines
from documents.docx_template_fill import populate_docx_template
from documents.envelope import pick_party_address
from documents import doc_properties
import firm_pack


FIRM_NAME = firm_profile.load_profile().firm_name
TEMPLATE_PATH = firm_pack.path("templates", "Client Care Letter Template", "Client Care Letter - Opening.docx")
LONDON_TZ = ZoneInfo("Europe/London")
CLIENT_TARGET = "client_correspondence"
PRELIMINARY_TARGET = "preliminary_docs"
TARGET_LABELS = {
    CLIENT_TARGET: "Correspondences",
    PRELIMINARY_TARGET: "Preliminary Docs",
}


def clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def normalise_graph_path(value: Any) -> str:
    return clean_text(value).replace("\\", "/").strip("/")


def normalise_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def safe_filename(value: str, *, fallback: str = "Client Letter") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "", str(value or "")).strip(" ._-")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:140].strip(" ._-") or fallback


def surname_for_name(name: str) -> str:
    parts = [part for part in re.split(r"\s+", clean_text(name)) if part]
    return safe_filename(parts[-1].upper() if parts else "CLIENT", fallback="CLIENT")


def salutation_for_name(name: str) -> str:
    parts = [part.strip(" ,") for part in re.split(r"\s+", clean_text(name)) if part.strip(" ,")]
    titles = {"mr", "mrs", "miss", "ms", "mx", "dr"}
    for part in parts:
        if part.rstrip(".").lower() not in titles:
            return part
    return parts[-1] if parts else "Client"


def current_london_date(today: dt.date | None = None) -> str:
    value = today or dt.datetime.now(LONDON_TZ).date()
    return f"{value.day} {value.strftime('%B %Y')}"


def split_address_lines(lines: Sequence[str]) -> list[str]:
    visible = [clean_text(line) for line in lines if clean_text(line)][:4]
    visible.extend([""] * (4 - len(visible)))
    return visible[:4]


def letterhead_template_data(
    details: Mapping[str, Any],
    address_lines: Sequence[str],
    *,
    today: dt.date | None = None,
) -> dict[str, Any]:
    client_name = clean_text(details.get("client_name") or details.get("matter_name"))
    lines = split_address_lines(address_lines)
    return {
        "ClientName": client_name,
        "ClientAddressLine1": lines[0],
        "ClientAddressLine2": lines[1],
        "ClientAddressLine3": lines[2],
        "ClientAddressLine4": lines[3],
        "ClientEmail": clean_text(details.get("email_primary")),
        "CurrentDate": current_london_date(today),
        "InternalCaseReferenceNumber": clean_text(details.get("company_reference")),
        "ClientSalutation": salutation_for_name(client_name),
        "ClientInstructions": "",
        "ClientAdvice": "",
    }


def _paragraph_text(paragraph: Paragraph) -> str:
    return clean_text(paragraph.text)


def _remove_paragraph(paragraph: Paragraph) -> None:
    element = paragraph._element
    parent = element.getparent()
    if parent is not None:
        parent.remove(element)


def _set_paragraph_text(paragraph: Paragraph, text: str) -> None:
    paragraph.clear()
    paragraph.add_run(text)


def _insert_paragraph_after(paragraph: Paragraph, text: str = "", *, bold: bool = False) -> Paragraph:
    new_element = OxmlElement("w:p")
    paragraph._p.addnext(new_element)
    new_paragraph = Paragraph(new_element, paragraph._parent)
    if text:
        run = new_paragraph.add_run(text)
        run.bold = bold
    return new_paragraph


def _body_paragraphs(body: str) -> list[str]:
    normalised = str(body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalised:
        return []
    return [line.rstrip() for line in normalised.split("\n")]


def _heading_text(heading: str) -> str:
    value = clean_text(heading)
    if not value:
        return ""
    return value if value.lower().startswith("re:") else f"Re: {value}"


def convert_ccl_template_to_letterhead(docx_path: Path, body: str, *, heading: str = "") -> None:
    paragraphs = _body_paragraphs(body)
    if not paragraphs:
        raise ValueError("Letter body is required.")

    doc = Document(docx_path)
    salutation = None
    closing = None
    for paragraph in doc.paragraphs:
        text = _paragraph_text(paragraph)
        if salutation is None and text.lower().startswith("dear "):
            salutation = paragraph
        if closing is None and text.lower().startswith("yours sincerely"):
            closing = paragraph

    if salutation is None or closing is None:
        raise ValueError("Could not identify salutation/closing paragraphs in the CCL template.")

    between = False
    for paragraph in list(doc.paragraphs):
        if paragraph._element is salutation._element:
            between = True
            continue
        if paragraph._element is closing._element:
            break
        if between:
            _remove_paragraph(paragraph)

    after_signature = False
    for paragraph in list(doc.paragraphs):
        text = _paragraph_text(paragraph)
        if after_signature:
            _remove_paragraph(paragraph)
        elif text.startswith(FIRM_NAME):
            _set_paragraph_text(paragraph, FIRM_NAME)
            after_signature = True

    cursor = salutation
    cursor = _insert_paragraph_after(cursor, "")
    title = _heading_text(heading)
    if title:
        cursor = _insert_paragraph_after(cursor, title, bold=True)
        cursor = _insert_paragraph_after(cursor, "")
    for line in paragraphs:
        cursor = _insert_paragraph_after(cursor, line)

    doc_properties.stamp(doc)
    doc.save(docx_path)


def render_letterhead_docx(
    output_path: Path,
    details: Mapping[str, Any],
    address_lines: Sequence[str],
    body: str,
    *,
    heading: str = "",
    today: dt.date | None = None,
) -> Path:
    populate_docx_template(TEMPLATE_PATH, output_path, letterhead_template_data(details, address_lines, today=today))
    convert_ccl_template_to_letterhead(output_path, body, heading=heading)
    return output_path


def _load_parties(matter_id: str) -> list[dict[str, Any]]:
    from clientdb_sql import list_parties

    return list_parties(matter_id)


def _client_address_lines(details: Mapping[str, Any], parties: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    warnings: list[str] = []
    picked = pick_party_address(parties, "Client", has_c8=bool(details.get("has_c8")))
    if picked.get("ok"):
        warning = clean_text(picked.get("warning"))
        if warning:
            warnings.append(warning)
        return split_address_lines([str(line) for line in picked.get("lines") or []]), warnings

    summary = clean_text(details.get("address_summary"))
    if summary:
        first = summary.split("|", 1)[0]
        _, _, address = first.partition(":")
        lines = normalise_postal_address_lines([address or first], max_lines=4)
        if lines:
            warnings.append("Address was taken from the search summary; check it before sending.")
            return split_address_lines(lines), warnings

    warnings.append(clean_text(picked.get("message")) or "No client address is recorded; address lines were left blank.")
    return ["", "", "", ""], warnings


def _direct_children_from_index(parent_path: str, *, item_type: str = "folder") -> list[dict[str, Any]]:
    return agwu_children.children_of(parent_path, item_type=item_type, caller="documents.letterhead")


_graph_children = agwu_children.graph_children


def _folder_score(item: Mapping[str, Any], target: str, surname: str) -> int:
    if clean_text(item.get("type")).lower() not in {"", "folder"}:
        return 0
    name = normalise_key(item.get("name"))
    surname_key = normalise_key(surname)
    score = 5 if surname_key and surname_key in name else 0
    if target == PRELIMINARY_TARGET:
        if "preliminary" in name and "doc" in name:
            return score + 120
        if name.startswith("preliminary"):
            return score + 100
        return 0
    if "correspondence" in name and "client" in name:
        return score + 130
    if name.startswith("correspondences") or name == "correspondence":
        return score + 90
    if name.startswith("correspondence") and not any(token in name for token in ("court", "counsel", "laa", "process", "other")):
        return score + 70
    return 0


def choose_destination_folder(
    matter_path: str,
    target: str,
    surname: str,
    *,
    access_token: str | None = None,
) -> dict[str, Any]:
    parent = normalise_graph_path(matter_path)
    children = _direct_children_from_index(parent, item_type="folder") or _graph_children(parent, access_token=access_token)
    scored = [
        (_folder_score(item, target, surname), dict(item))
        for item in children
    ]
    scored = [(score, item) for score, item in scored if score > 0 and clean_text(item.get("path"))]
    if not scored:
        visible = ", ".join(clean_text(item.get("name")) for item in children[:10])
        return {
            "ok": False,
            "message": f"No {TARGET_LABELS.get(target, target)} folder was found under the matter folder. Visible folders: {visible}",
        }
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return {"ok": True, **scored[0][1]}


def destination_exists(destination: str, access_token: str | None = None) -> bool:
    try:
        graph_files.metadata(destination, access_token=access_token)
        return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise


def allocate_destination(destination: str, access_token: str | None = None) -> str:
    path = normalise_graph_path(destination)
    if not destination_exists(path, access_token=access_token):
        return path
    parent, _, name = path.rpartition("/")
    stem, dot, suffix = name.rpartition(".")
    if not dot:
        stem, suffix = name, ""
    else:
        suffix = "." + suffix
    for number in range(2, 1000):
        candidate = f"{parent}/{stem} ({number}){suffix}" if parent else f"{stem} ({number}){suffix}"
        if not destination_exists(candidate, access_token=access_token):
            return candidate
    raise RuntimeError(f"Could not allocate a unique destination for {destination}")


def letter_filename(client_name: str, heading: str = "") -> str:
    surname = surname_for_name(client_name)
    topic = safe_filename(clean_text(heading), fallback="")
    middle = f" - {topic}" if topic else ""
    return f"Letter to Client{middle} - {surname}.docx"


def _record_output(result: Mapping[str, Any], *, body: str, heading: str, target: str) -> None:
    try:
        from usage import output_feedback

        output_feedback.record_output_once(
            {
                "artefact_type": "document",
                "client_name": clean_text(result.get("client_name")),
                "matter_ref": clean_text(result.get("matter_ref")),
                "path_or_message_id": clean_text(result.get("destination")),
                "template_used": str(TEMPLATE_PATH.relative_to(REPO_ROOT)),
                "title_or_subject": clean_text(heading) or "Letter to Client",
                "prompt_summary": "caseforge-chat letterhead body",
                "agent_version": "caseforge-chat-letterhead",
                "content_hash": hashlib.sha256(body.encode("utf-8")).hexdigest(),
                "metadata": {
                    "target": target,
                    "source": "caseforge-chat-letterhead",
                    "graph_item_id": clean_text(result.get("id")),
                },
            }
        )
    except Exception:
        pass


def make_letterhead(
    query: str,
    body: str,
    *,
    heading: str = "",
    target: str = CLIENT_TARGET,
    access_token: str | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    query_text = clean_text(query)
    if len(query_text) < 2:
        return {"ok": False, "message": "Enter a client name, email, phone, or reference."}
    if not clean_text(body):
        return {"ok": False, "message": "Paste or write the letter text first."}
    if target not in TARGET_LABELS:
        target = CLIENT_TARGET
    if not TEMPLATE_PATH.exists():
        return {"ok": False, "message": "The letterhead template is not available."}

    try:
        import agwu
    except Exception as exc:
        return {"ok": False, "message": user_safe_error(exc, "The client database lookup")}

    try:
        _result = agwu.resolve_client(query_text, limit=5, caller="documents.letterhead.make_letterhead")
        rows = [m.row for m in _result.matches]
        was_exact = bool(_result.top and "exact_search" in _result.top.match_sources)
    except Exception as exc:
        return {"ok": False, "message": user_safe_error(exc, "Client search")}
    if not rows:
        return {"ok": False, "message": f"No client match found for {query_text}."}

    row = dict(rows[0])
    if clean_text(row.get("closed_at")):
        return {"ok": False, "message": f"{clean_text(row.get('client_name') or query_text)} appears to be closed. Ask explicitly if you want an archive/reference letter."}
    matter_id = clean_text(row.get("matter_id"))
    if not matter_id:
        return {"ok": False, "message": "Matched client has no matter_id."}

    details = notice_of_acting.fetch_matter_details(matter_id, row)
    client_name = clean_text(details.get("client_name") or details.get("matter_name") or query_text)
    if not client_name:
        return {"ok": False, "message": "Matched matter has no client name."}

    matter_path = normalise_graph_path(matter_helper.matter_path_for_row(details, query_text))
    if not matter_path:
        return {"ok": False, "message": "No live matter folder was found for the matched client."}

    parties = _load_parties(matter_id)
    address_lines, warnings = _client_address_lines(details, parties)
    if not was_exact:
        warnings = list(warnings) + [
            f"No exact match for '{query_text}' — this letter was addressed to the "
            f"closest match, {client_name}. Check it is the right client."
        ]
    surname = surname_for_name(client_name)
    folder = choose_destination_folder(matter_path, target, surname, access_token=access_token)
    if not folder.get("ok"):
        return {"ok": False, "message": clean_text(folder.get("message"))}
    folder_path = normalise_graph_path(folder.get("path"))
    filename = letter_filename(client_name, heading)

    with tempfile.TemporaryDirectory(prefix="caseforge-chat-letterhead-") as tmp:
        local_path = Path(tmp) / filename
        render_letterhead_docx(local_path, details, address_lines, body, heading=heading, today=today)
        destination = allocate_destination(f"{folder_path}/{filename}", access_token=access_token)
        uploaded = graph_files.upload(local_path, destination, access_token=access_token, conflict_behavior="fail")

    result = {
        "ok": True,
        "client_name": client_name,
        "matter_id": matter_id,
        "matter_ref": clean_text(details.get("company_reference")),
        "filename": filename,
        "destination": destination,
        "folder": clean_text(folder.get("name")) or TARGET_LABELS[target],
        "webUrl": clean_text(uploaded.get("webUrl")),
        "id": clean_text(uploaded.get("id")),
        "warnings": warnings,
        "target": target,
        "was_fuzzy_resolved": not was_exact,
    }
    _record_output(result, body=body, heading=heading, target=target)
    return result
