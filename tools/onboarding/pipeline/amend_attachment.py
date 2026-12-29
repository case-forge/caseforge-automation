from __future__ import annotations

import difflib
import hashlib
import io
import re
import urllib.parse
from typing import Any, Callable

from onboarding.pipeline import amend

KEY_RE = re.compile(r"\[auto, msg ([0-9a-f]{8,40})\]")
_END_RE = re.compile(r"^\s*(statement of truth|i believe that the facts)", re.IGNORECASE)
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", " ": " "})
MIN_LIKENESS = 0.35
LOOK_BACK_DAYS = 60
INTRO = (
    "The client sent the statement back with their own changes made in it (the attached Word file). "
    "Each change below is theirs, word for word, taken from that file:"
)


def message_key(text: str) -> str:
    found = KEY_RE.search(str(text or ""))
    return found.group(1) if found else ""


def _key_of(message_id: str) -> str:
    return hashlib.sha1(str(message_id or "").encode("utf-8")).hexdigest()[:16]


def _norm(text: str) -> str:
    return " ".join(str(text or "").translate(_QUOTES).split())


def _body_lines(docx_bytes: bytes) -> list[tuple[bool, str]]:
    from docx import Document

    doc = Document(io.BytesIO(docx_bytes))
    out: list[tuple[bool, str]] = []
    started = False
    for paragraph in doc.paragraphs:
        text = paragraph.text or ""
        if not started:
            started = bool(amend._NUMBER_RE.match(text))
        if not started:
            continue
        if _END_RE.match(text):
            break
        body = _norm(amend.strip_number(text))
        if body:
            out.append((bool(amend._NUMBER_RE.match(text)), body))
    return out


def headings(docx_bytes: bytes) -> set[str]:
    return {text.lower() for numbered, text in _body_lines(docx_bytes) if not numbered}


def client_paragraphs(docx_bytes: bytes, ignore: set[str] | None = None) -> list[str]:
    skip = ignore or set()
    return [text for numbered, text in _body_lines(docx_bytes) if numbered or text.lower() not in skip]


def _quote(text: str) -> str:
    return f'"{text}"'


def changes_text(ours: list[dict[str, Any]], theirs: list[str]) -> str:
    mine = [_norm(p["text"]) for p in ours]
    if not mine or not theirs:
        return ""
    words = difflib.SequenceMatcher(a=" ".join(mine).lower().split(), b=" ".join(theirs).lower().split(), autojunk=False)
    if words.ratio() < MIN_LIKENESS:
        raise ValueError("the attached document is not the statement we sent")
    lines: list[str] = []
    numbers = [int(p["para"]) for p in ours]
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=mine, b=theirs, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        new = theirs[j1:j2]
        if op == "delete":
            lines.extend(f"Remove paragraph {n}." for n in numbers[i1:i2])
        elif op == "insert":
            where = f"After paragraph {numbers[i1 - 1]}" if i1 else f"Before paragraph {numbers[0]}"
            lines.extend(f"{where}, add a new paragraph: {_quote(t)}" for t in new)
        elif i2 - i1 == j2 - j1:
            lines.extend(f"Paragraph {n} should read: {_quote(t)}" for n, t in zip(numbers[i1:i2], new))
        else:
            span = f"paragraph {numbers[i1]}" if i2 - i1 == 1 else f"paragraphs {numbers[i1]} to {numbers[i2 - 1]}"
            lines.append(f"Replace {span} with these {len(new)} paragraph(s), in this order: " + " ".join(_quote(t) for t in new))
    return "\n".join(lines)


def _find_message(client: Any, address: str, key: str) -> str:
    import datetime as dt

    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=LOOK_BACK_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    safe = str(address or "").strip().replace("'", "''")
    if not safe:
        return ""
    params = {
        "$filter": f"from/emailAddress/address eq '{safe}' and receivedDateTime ge {since}",
        "$select": "id,receivedDateTime,hasAttachments",
        "$top": "100",
    }
    payload = client.graph("GET", client.mailbox_path("/messages"), params=params)
    for row in (payload or {}).get("value", []) or []:
        if _key_of(row.get("id")) == key:
            return str(row["id"]) if row.get("hasAttachments") else ""
    return ""


def _word_files(client: Any, message_id: str) -> list[tuple[str, bytes]]:
    import base64

    from mail_attachments import fetch_real_attachments

    out = []
    for row in fetch_real_attachments(client, message_id):
        if str(row.get("name") or "").lower().endswith(".docx"):
            out.append((str(row["name"]), base64.b64decode(row["content_bytes"])))
    return out


def attached_changes(
    email_text: str, client_email: str, ours_docx: bytes, *, client: Any = None,
    fetch: Callable[[str, str], list[tuple[str, bytes]]] | None = None,
) -> tuple[str, str]:
    key = message_key(email_text)
    if not key:
        return "", ""
    try:
        if fetch is None:
            from onboarding.pipeline import court_common as cc

            mail = client or cc.mail_client()
            message_id = _find_message(mail, client_email, key)
            files = _word_files(mail, message_id) if message_id else []
        else:
            files = fetch(client_email, key)
    except Exception as exc:
        return "", f"The client's attachment could not be read ({type(exc).__name__}): the round is made from the email's words."
    if not files:
        return "", ""
    ours = amend.statement_paragraphs(ours_docx)
    best: tuple[float, str, str] | None = None
    for name, data in files:
        try:
            theirs = client_paragraphs(data, headings(ours_docx))
            text = changes_text(ours, theirs)
        except Exception:
            continue
        likeness = difflib.SequenceMatcher(a=[_norm(p["text"]) for p in ours], b=theirs, autojunk=False).ratio()
        if best is None or likeness > best[0]:
            best = (likeness, name, text)
    if best is None:
        return "", "A Word file was attached but it is not the statement we sent: the round is made from the email's words."
    _likeness, name, text = best
    if not text:
        return "", f"The attached statement ({name}) has no changes to its numbered paragraphs."
    return f"{INTRO}\n{text}", f"The changes in the attached statement ({name}) were read paragraph by paragraph."
