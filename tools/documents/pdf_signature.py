#!/usr/bin/env python3

from __future__ import annotations

import io
import re
from dataclasses import dataclass

SIGNED = "signed"
UNSIGNED = "unsigned"
UNVERIFIABLE = "unverifiable"

VECTOR_CURVES_MIN = 4

_SIGNED_LABEL_RE = re.compile(r"(?im)^[ \t]*signed\b")
_SIGNED_SAME_LINE_RE = re.compile(r"(?im)^[ \t]*signed\b[ \t]*[:.]?[ \t]*([^\s:.][^\n]*)$")
_DATED_LINE_RE = re.compile(r"(?im)^[ \t]*date[d]?\b[^\n]*$")
_TRUTH_RE = re.compile(r"(?i)statement of truth|believe\s+(?:that\s+)?the\s+facts")
_DATE_RE = re.compile(
    r"\b\d{1,2}(?:st|nd|rd|th)?[ \t/.\-]+(?:\d{1,2}|[A-Za-z]{3,9})[ \t/.\-]+\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b"
)
_LABEL_LINE_RE = re.compile(r"(?i)^\s*(signed|dated?|name|print(ed)?|position|signature|statement|page|case|claim)\b")
_PLACEHOLDER_PROMPT_RE = re.compile(
    r"(?i)[\W_]*(your |the )?(signature|sign here|signed here|applicant|respondent|client|name here)( here)?[\W_]*"
)
_ANNOTATION_SUBTYPES = ("/Ink", "/Stamp", "/FreeText")


_SIG_MIN_H, _SIG_MAX_H, _SIG_MIN_W, _SIG_MAX_W = 8.0, 160.0, 20.0, 380.0
_SIG_ABOVE, _SIG_BELOW = 60.0, 90.0
_SIG_MAX_AREA, _SIG_TOP_FRACTION = 0.35, 0.10


def _signature_image_at_label(data: bytes, index: int) -> bool:
    import pdfplumber

    with pdfplumber.open(io.BytesIO(data)) as pdf:
        page = pdf.pages[index]
        labels = [w for w in page.extract_words() if re.match(r"signed(?:[:._\W]|$)", w["text"].strip().lower())]
        if not labels:
            return False
        label = max(labels, key=lambda w: w["top"])
        for img in page.images:
            width, height = float(img["x1"]) - float(img["x0"]), float(img["bottom"]) - float(img["top"])
            if not (_SIG_MIN_W <= width <= min(_SIG_MAX_W, page.width * 0.7) and _SIG_MIN_H <= height <= _SIG_MAX_H):
                continue
            if width * height > _SIG_MAX_AREA * page.width * page.height or float(img["top"]) < _SIG_TOP_FRACTION * page.height:
                continue
            if float(img["bottom"]) >= label["top"] - _SIG_ABOVE and float(img["top"]) <= label["bottom"] + _SIG_BELOW:
                return True
    return False


@dataclass(frozen=True)
class Assessment:
    status: str
    reason: str


def _is_blank_mark(text: str) -> bool:
    stripped = text.strip()
    if not any(ch.isalnum() for ch in stripped):
        return True
    if re.fullmatch(r"[\[\(<].*[\]\)>]", stripped):
        return True
    return bool(_PLACEHOLDER_PROMPT_RE.fullmatch(stripped))


def _name_on_next_line(after: str) -> bool:
    lines = [ln.strip() for ln in after.splitlines()[1:] if ln.strip()]
    if not lines:
        return False
    line = lines[0]
    if _LABEL_LINE_RE.match(line) or _is_blank_mark(line):
        return False
    letters = sum(ch.isalpha() for ch in line)
    return letters >= 2 and len(line) <= 60 and not line[0].isdigit()


def _has_value_signature_field(reader) -> bool:
    try:
        fields = reader.get_fields() or {}
    except Exception:
        return False
    return any(str(f.get("/FT")) == "/Sig" and f.get("/V") not in (None, "") for f in fields.values())


def _annotation_mark(page) -> bool:
    for ref in page.get("/Annots") or []:
        try:
            annot = ref.get_object()
        except Exception:
            continue
        if str(annot.get("/Subtype")) not in _ANNOTATION_SUBTYPES:
            continue
        if annot.get("/InkList") or annot.get("/AP") or str(annot.get("/Contents") or "").strip():
            return True
    return False


def _signature_strokes_at_label(data: bytes, index: int) -> bool:
    try:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(data)) as pdf:
            page = pdf.pages[index]
            labels = [w for w in page.extract_words() if re.match(r"signed(?:[:._\W]|$)", w["text"].strip().lower())]
            if not labels:
                return False
            label = max(labels, key=lambda w: w["top"])
            curves = 0
            for shape in page.curves:
                path = shape.get("path") or []
                if not shape.get("stroke") or shape.get("fill") or not path or path[-1][0] == "h":
                    continue
                if float(shape["bottom"]) < label["top"] - _SIG_ABOVE or float(shape["top"]) > label["bottom"] + _SIG_BELOW:
                    continue
                curves += sum(1 for step in path if step[0] == "c")
            return curves >= VECTOR_CURVES_MIN
    except Exception:
        return False


_VALUE_ABOVE, _VALUE_BELOW = 14.0, 6.0
_SIGNED_WORD_RE = re.compile(r"signed(?:[:._\W]|$)")
_DATED_WORD_RE = re.compile(r"dated?(?:[:._\W]|$)")


def _value_right_of(page, label: dict) -> str:
    prefix = re.match(r"\w+[:.]?", label["text"].lower())
    label_chars = label["chars"][: prefix.end()] if prefix else label["chars"]
    start = max(float(c["x1"]) for c in label_chars)
    chars = [
        c
        for c in page.chars
        if float(c["x0"]) >= start - 0.5
        and c["text"] != "_"
        and float(c["top"]) <= label["bottom"] + _VALUE_BELOW
        and float(c["bottom"]) >= label["top"] - _VALUE_ABOVE
    ]
    tokens: list[str] = []
    previous = None
    for char in sorted(chars, key=lambda c: float(c["x0"])):
        if not char["text"].strip():
            previous = None
            continue
        gap = float(char["x0"]) - float(previous["x1"]) if previous else 0.0
        if previous is None or gap > 0.2 * float(char.get("size") or 10):
            tokens.append("")
        tokens[-1] += char["text"]
        previous = char
    return " ".join(t for t in tokens if any(ch.isalnum() for ch in t))


def _overlaid_values(data: bytes, index: int) -> tuple[str, str]:
    try:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(data)) as pdf:
            page = pdf.pages[index]
            words = page.extract_words(return_chars=True)
            labels = [w for w in words if _SIGNED_WORD_RE.match(w["text"].strip().lower())]
            if not labels:
                return "", ""
            signed = max(labels, key=lambda w: w["top"])
            dated = [w for w in words if _DATED_WORD_RE.match(w["text"].strip().lower()) and w["top"] > signed["bottom"]]
            date_value = _value_right_of(page, min(dated, key=lambda w: w["top"])) if dated else ""
            return _value_right_of(page, signed), date_value
    except Exception:
        return "", ""


def _signing_page(texts: list[str]) -> int | None:
    with_label = [i for i, text in enumerate(texts) if _SIGNED_LABEL_RE.search(text)]
    if not with_label:
        return None
    truth = [i for i, text in enumerate(texts) if _TRUTH_RE.search(text)]
    if truth:
        after = [i for i in with_label if i >= truth[-1]]
        if after:
            return after[0]
    return with_label[-1]


def assess(data: bytes) -> Assessment:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        pages = reader.pages
        if not len(pages):
            return Assessment(UNVERIFIABLE, "unreadable")
        texts = [(page.extract_text() or "") for page in pages]
        if _has_value_signature_field(reader):
            return Assessment(SIGNED, "digital_signature")
        index = _signing_page(texts)
        if index is not None:
            labels = list(_SIGNED_LABEL_RE.finditer(texts[index]))
            page = pages[index]
            if len(page.images) and _signature_image_at_label(data, index):
                return Assessment(SIGNED, "image")
            if _annotation_mark(page):
                return Assessment(SIGNED, "annotation")
            if _signature_strokes_at_label(data, index):
                return Assessment(SIGNED, "vector_drawing")
            signed_value, date_value = _overlaid_values(data, index)
            if signed_value and not _is_blank_mark(signed_value) and sum(ch.isalpha() for ch in signed_value) >= 2:
                return Assessment(SIGNED, "typed_name")
            after = texts[index][labels[-1].start():]
            first_line = after.splitlines()[0] if after.splitlines() else ""
            same = _SIGNED_SAME_LINE_RE.search(first_line)
            if same and not _is_blank_mark(same.group(1)):
                return Assessment(SIGNED, "typed_name")
            if _name_on_next_line(after):
                return Assessment(SIGNED, "typed_name")
            dated = _DATED_LINE_RE.search(after)
            if dated and _DATE_RE.search(dated.group(0)):
                return Assessment(SIGNED, "date")
            if _DATE_RE.search(date_value):
                return Assessment(SIGNED, "date")
            return Assessment(UNSIGNED, "blank_signing_block")
        if not any(t.strip() for t in texts):
            if any(len(p.images) for p in pages):
                return Assessment(UNVERIFIABLE, "scan_no_text")
            return Assessment(UNVERIFIABLE, "unreadable")
        return Assessment(UNSIGNED, "no_signing_block")
    except Exception:
        return Assessment(UNVERIFIABLE, "unreadable")


def pdf_is_signed(data: bytes) -> bool | None:
    verdict = assess(data)
    if verdict.status == SIGNED:
        return True
    if verdict.status == UNSIGNED:
        return False
    return True if verdict.reason == "scan_no_text" else None
