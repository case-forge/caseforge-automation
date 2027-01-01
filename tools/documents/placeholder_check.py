#!/usr/bin/env python3
"Find placeholder text (\"TBC\", \"to be confirmed\", a court heading left as \"IN THE XXX\", \"[to confirm]\") in an"

from __future__ import annotations

import base64
import io
import re
import sys
import zipfile
from pathlib import Path
from typing import Any, Iterable

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zip_safe import read_member

PLACEHOLDER_RE = re.compile(r"\bTBC\b|\bTBA\b|to be confirmed|to be advised", re.IGNORECASE)

_COURT_LINE_RE = re.compile(r"^\s*(in\s+the\b[^\t\n]*?)\s*(?:\t.*|case\s+no\b.*)?$", re.IGNORECASE)
_XXX_RE = re.compile(r"\b[Xx]{3,}\b")
_COURT_MARKER_RE = re.compile(r"\[[^\]\n]{0,60}\bcourt\b[^\]\n]{0,60}\]", re.IGNORECASE)
_MARKER_WORDS_RE = re.compile(r"insert|name|confirm|tbc|tba|\?", re.IGNORECASE)


_BRACKET_MARKER_RE = re.compile(
    r"\[(?:[^\]\n]{0,50}\b(?:confirm|tbc|tba|insert)\b[^\]\n]{0,50}|\s*(?:court|date(?: of [a-z ]{1,30})?|name|address)\s*)\]",
    re.IGNORECASE,
)
_TEMPLATE_KEY_RE = re.compile(r"\{\{[^}\n]{1,60}\}\}")


def _court_marker(marker: str) -> bool:
    inner = marker[1:-1]
    return inner == inner.upper() or bool(_MARKER_WORDS_RE.search(inner))


_NOT_A_PLACE_RE = re.compile(r"^\s*(?:case\s+no\b|between\b|applicant\b|respondent\b|in\s+the\b|and\b)", re.IGNORECASE)


def _place_on_next_line(lines: list[str], index: int) -> bool:
    "A court-order layout puts the place in its own paragraph under \"In the Family Court at\": the next"
    for following in lines[index + 1 : index + 4]:
        candidate = following.strip()
        if not candidate:
            continue
        return not (_NOT_A_PLACE_RE.match(candidate) or _XXX_RE.search(candidate) or _COURT_MARKER_RE.search(candidate))
    return False


_NAMED_COURT_RE = re.compile(r"^\s*(?:the\s+)?(?:family|county|high|magistrates[’']?)\s+court(?:\s+sitting)?\s+at\s+\S", re.IGNORECASE)


def _court_named_on_next_line(lines: list[str], index: int) -> bool:
    "A layout that breaks the heading after \"In the\" puts the whole court on the next non-empty line."
    for following in lines[index + 1 : index + 4]:
        candidate = following.strip()
        if not candidate:
            continue
        return bool(_NAMED_COURT_RE.match(candidate)) and not (_XXX_RE.search(candidate) or _COURT_MARKER_RE.search(candidate))
    return False


def heading_placeholders(text: str) -> list[str]:
    "The court heading lines in ``text`` that name no real court: \"IN THE XXX\", a lone \"IN THE\","
    found: list[str] = []

    def add(phrase: str) -> None:
        if phrase not in found:
            found.append(phrase)

    lines = (text or "").splitlines()
    for index, line in enumerate(lines):
        match = _COURT_LINE_RE.match(line)
        if match:
            court = re.sub(r"\s+", " ", match.group(1)).strip()
            rest = court[len("in the"):].strip()
            if not rest:
                if not _court_named_on_next_line(lines, index):
                    add(f'court heading "{court}" names no court')
            elif re.search(r"(?i)\bcourt\s+(?:sitting\s+)?at$", rest):
                if not _place_on_next_line(lines, index):
                    add(f'court heading "{court}" names no court')
            elif _XXX_RE.search(rest) and ("court" in rest.lower() or _XXX_RE.fullmatch(rest)):
                add(f'court heading "{court}"')
        for marker in _COURT_MARKER_RE.findall(line):
            if _court_marker(marker):
                add(marker)
    return found


class PlaceholderInDraft(ValueError):
    "Kept for callers that still catch it. Nothing raises it now: a draft holding placeholder text is made with a"


def find_hard_placeholders(text: str) -> list[str]:
    "The distinct \"TBC\" / \"to be confirmed\" phrases in ``text``, as written, then any court heading naming no court."
    seen: list[str] = []
    for match in PLACEHOLDER_RE.finditer(text or ""):
        if match.group(0) not in seen:
            seen.append(match.group(0))
    return seen + [phrase for phrase in heading_placeholders(text) if phrase not in seen]


def find_unfinished_markers(text: str) -> list[str]:
    "Markers a document writer leaves for a person to fill (\"[court]\", \"[to confirm]\", \"{{ClientName}}\"). A draft"
    seen: list[str] = []
    for pattern in (_BRACKET_MARKER_RE, _TEMPLATE_KEY_RE):
        for match in pattern.finditer(text or ""):
            if match.group(0) not in seen:
                seen.append(match.group(0))
    return seen


def find_placeholders(text: str) -> list[str]:
    "Every placeholder in ``text``: the hard ones, then the unfinished markers."
    hard = find_hard_placeholders(text)
    return hard + [m for m in find_unfinished_markers(text) if m not in hard]


def read_attachment(name: str, data: bytes) -> str:
    "The text of a .docx or .pdf attachment, \"\" for any other kind. Raises when the file cannot be read."
    lower = str(name or "").lower()
    if lower.endswith(".docx"):
        xml = read_member(zipfile.ZipFile(io.BytesIO(data)), "word/document.xml").decode("utf-8", "ignore")
        return re.sub(r"<[^>]+>", "", re.sub(r"<w:tab/>", "\t", xml.replace("</w:p>", "\n")))
    if lower.endswith(".pdf"):
        from pypdf import PdfReader

        return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)
    return ""


def attachment_text(name: str, data: bytes) -> str:
    "The readable text of a .docx or .pdf attachment; \"\" for anything else or anything unreadable."
    try:
        return read_attachment(name, data)
    except Exception:
        return ""


def _draft_texts(payload: dict[str, Any]) -> Iterable[tuple[str, str]]:
    "``(where, text)`` for a Graph draft payload's subject, body and readable attachments."
    body = without_note(str((payload.get("body") or {}).get("content") or ""))
    yield "subject", plain_subject(payload.get("subject"))
    yield "body", re.sub(r"<[^>]+>", " ", body)
    attachments: Iterable[dict[str, Any]] = payload.get("attachments") or []
    for attachment in attachments:
        raw = attachment.get("contentBytes")
        if not raw:
            continue
        name = str(attachment.get("name") or "attachment")
        try:
            data = base64.b64decode(raw)
        except Exception:
            continue
        yield name, attachment_text(name, data)


def draft_hard_placeholders(payload: dict[str, Any]) -> list[str]:
    "Where a Graph draft payload holds TBC-style placeholder text: \"body: TBC\", \"Draft-OO-SMITH.docx: to be confirmed\"."
    return [f"{where}: {phrase}" for where, text in _draft_texts(payload) for phrase in find_hard_placeholders(text)]


def draft_unfinished_markers(payload: dict[str, Any]) -> list[str]:
    "Where a Graph draft payload holds any placeholder, TBC and bracketed markers alike: \"body: [to confirm]\","
    return [f"{where}: {phrase}" for where, text in _draft_texts(payload) for phrase in find_placeholders(text)]


NOTE_PREFIX = "AI DRAFTED - NOT READY TO SEND"
_NOTE_BLOCK = re.compile(r"<(p|div)\b[^>]*>(?:(?!</?(?:p|div)\b).)*?" + NOTE_PREFIX + r"(?:(?!</?(?:p|div)\b).)*</\1>", re.I | re.S)
_SUBJECT_NOTE = re.compile(NOTE_PREFIX + r"\s*:?\s*", re.I)


def plain_subject(subject: Any) -> str:
    "A subject without the warning. Anything that knows an email by its subject compares this."
    text = str(subject or "")
    return _SUBJECT_NOTE.sub("", text, count=1).lstrip() if _SUBJECT_NOTE.search(text) else text


def without_note(content: str) -> str:
    "A draft's body without the warning, whose own words (\"body: TBC\") are not something left to fill in."
    text = _NOTE_BLOCK.sub("", content or "")
    return re.sub(rf"(?m)^\s*{NOTE_PREFIX}[^\n]*\n?", "", text)


def unfinished_note(found: list[str], content_type: str = "HTML") -> str:
    "The warning put at the top of a draft that holds placeholder text."
    text = NOTE_PREFIX + ". Still to fill in or check: " + "; ".join(found)
    if str(content_type).upper() == "HTML":
        import html

        return f'<p><b style="color:#b00020">{html.escape(text)}</b></p>'
    return text + "\n\n"


def with_unfinished_note(payload: dict[str, Any]) -> dict[str, Any]:
    "``payload`` with the warning on its subject and above its body when it holds placeholder text, else unchanged. Said on"
    if NOTE_PREFIX in str((payload.get("body") or {}).get("content") or ""):
        return payload
    found = draft_unfinished_markers(payload)
    if not found:
        return payload

    print(f"[placeholder_check] draft made with placeholder text: {'; '.join(found)}", file=sys.stderr)
    body = dict(payload.get("body") or {})
    body["content"] = unfinished_note(found, body.get("contentType", "HTML")) + str(body.get("content") or "")
    subject = {"subject": f"{NOTE_PREFIX}: {payload['subject']}"} if payload.get("subject") else {}
    return {**payload, **subject, "body": body}


def _scan_main() -> int:
    "``python3 -m documents.placeholder_check NAME < file``: the placeholders in one attachment, as a JSON list. Its own"
    import json

    if len(sys.argv) != 2 or sys.argv[1] in ("-h", "--help"):
        print(_scan_main.__doc__)
        return 0 if len(sys.argv) == 2 else 2
    try:
        text = read_attachment(sys.argv[1], sys.stdin.buffer.read())
    except Exception:
        return 1
    print(json.dumps(find_placeholders(text)))
    return 0


if __name__ == "__main__":
    raise SystemExit(_scan_main())
