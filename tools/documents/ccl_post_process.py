#!/usr/bin/env python3

from __future__ import annotations

import sys
from pathlib import Path

from docx import Document
from docx.shared import Pt

_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import firm_profile
from documents import doc_properties

SIGNATURE_MARK = firm_profile.load_profile().firm_short_name


def compact_address_block(doc: Document) -> None:
    paragraphs = doc.paragraphs
    email_idx = None
    for idx, para in enumerate(paragraphs[:15]):
        if para.text.strip().lower().startswith("email:"):
            email_idx = idx
            break
    if email_idx is None or email_idx < 2:
        return
    addr_start = 1
    spacer_idx = email_idx - 1
    if spacer_idx <= addr_start:
        return
    to_remove = [paragraphs[i] for i in range(addr_start, spacer_idx) if not paragraphs[i].text.strip()]
    for para in to_remove:
        para._element.getparent().remove(para._element)


def compact_header(doc: Document) -> None:
    header: list = []
    for para in doc.paragraphs[:30]:
        if para.text.strip().lower().startswith("dear "):
            break
        header.append(para)
    email_idx = next((i for i, p in enumerate(header) if p.text.strip().lower().startswith("email:")), None)
    ref_idx = next(
        (
            i
            for i, p in enumerate(header)
            if "our reference" in p.text.strip().lower() or "our ref:" in p.text.strip().lower()
        ),
        None,
    )
    if email_idx is None or ref_idx is None or ref_idx <= email_idx + 1:
        return
    for blank in header[email_idx + 1 : ref_idx]:
        if not blank.text.strip():
            blank._element.getparent().remove(blank._element)


def remove_blank_advice_paragraphs(doc: Document) -> None:
    in_advice = False
    for para in doc.paragraphs:
        text = para.text.strip()
        if text == "Our Advice":
            in_advice = True
            continue
        if in_advice and text.startswith("Duration Of The Case"):
            break
        if in_advice and not text:
            para._element.getparent().remove(para._element)


def fix_signature(doc: Document) -> None:
    for para in doc.paragraphs:
        if para.text.strip() != SIGNATURE_MARK:
            continue
        for run in para.runs:
            run.font.name = "Cochocib Script Latin Pro"
            run.font.bold = True
            run.font.size = Pt(24)


def tighten_margins(doc: Document) -> None:
    for section in doc.sections:
        section.top_margin = Pt(36)
        section.bottom_margin = Pt(36)


def tighten_paragraph_spacing(doc: Document, *, max_space_after=None) -> None:
    cap = max_space_after or Pt(4)
    for para in doc.paragraphs:
        space_after = para.paragraph_format.space_after
        if space_after is not None and space_after > cap:
            para.paragraph_format.space_after = cap


_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _w(tag: str) -> str:
    return f"{{{_W_NS}}}{tag}"


def strip_stale_layout_markers(doc: Document) -> None:
    for marker in list(doc.element.body.iter(_w("lastRenderedPageBreak"))):
        marker.getparent().remove(marker)


def strip_trailing_breaks(doc: Document) -> None:
    paragraphs = doc.paragraphs
    while paragraphs and not paragraphs[-1].text.strip() and not paragraphs[-1]._p.findall(f".//{_w('drawing')}"):
        element = paragraphs[-1]._element
        element.getparent().remove(element)
        paragraphs = doc.paragraphs
    if not paragraphs:
        return
    for run in reversed(paragraphs[-1].runs):
        if run.text.replace("\n", "").strip():
            break
        run._r.getparent().remove(run._r)


def keep_signoff_together(doc: Document) -> None:
    paragraphs = doc.paragraphs
    start = None
    for idx in range(len(paragraphs) - 1, -1, -1):
        if paragraphs[idx].text.strip().lower().startswith(("yours sincerely", "yours faithfully")):
            start = idx
            break
    if start is None:
        return
    lead = start - 1
    while lead >= 0 and not paragraphs[lead].text.strip():
        lead -= 1
    block = paragraphs[(lead if lead >= 0 else start):]
    for para in block:
        para.paragraph_format.keep_together = True
    for para in block[:-1]:
        para.paragraph_format.keep_with_next = True


def post_process(path: Path) -> None:
    doc = Document(path)
    compact_address_block(doc)
    compact_header(doc)
    remove_blank_advice_paragraphs(doc)
    fix_signature(doc)
    tighten_margins(doc)
    tighten_paragraph_spacing(doc)
    strip_stale_layout_markers(doc)
    strip_trailing_breaks(doc)
    keep_signoff_together(doc)
    doc_properties.stamp(doc)
    doc.save(path)


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: ccl_post_process.py <path-to-docx>", file=sys.stderr)
        return 2
    post_process(Path(sys.argv[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
