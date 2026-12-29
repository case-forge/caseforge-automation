#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import firm_profile
from documents.letters import checks as letter_checks
from documents.letters import kinds as letter_kinds

FIRM_NAME = firm_profile.load_profile().firm_name
SIGNATURE_MARK = firm_profile.load_profile().firm_short_name

_PLACEHOLDER_RE = re.compile(r"\{\{[^}<]+\}\}")
_MERGEFIELD_RE = re.compile(r"MERGEFIELD\s+([A-Za-z0-9_./-]+)")
_WT_RE = re.compile(r"<w:(?:t|instrText)[^>]*>(.*?)</w:(?:t|instrText)>", re.DOTALL)

_COURT_REF_RE = re.compile(
    r"\b(?:[A-Z]{2}\d{2}[A-Z]\d{5,6}|FL\d{3}-\d{4}-\d+|"
    r"C100-\d{4}-\d+|C\d{3}/\d{4}/\d+)\b",
    re.IGNORECASE,
)

_FIRM_REF_RE = re.compile(r"\d{6}/\d{2}[A-Z]{2}", re.IGNORECASE)

_POSTCODE_RE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", re.IGNORECASE)

_PRESENT_TENSE_PATTERNS = [
    (re.compile(r"\bYou tell us\b", re.IGNORECASE), "You tell us → You told us"),
    (re.compile(r"\bYou say\b", re.IGNORECASE), "You say → You said"),
    (re.compile(r"\bYou further tell us\b", re.IGNORECASE), "You further tell us → You further told us"),
    (re.compile(r"\bYou confirm that\b", re.IGNORECASE), "You confirm that → You confirmed that"),
    (re.compile(r"\bYou further instruct us that\b", re.IGNORECASE), "You further instruct us that → You further instructed us that"),
    (re.compile(r"\bYou instruct us\b", re.IGNORECASE), "You instruct us → You instructed us"),
    (re.compile(r"\bYou state\b", re.IGNORECASE), "You state → You stated"),
]

_POLICE_KEYWORDS_RE = re.compile(
    r"\b(?:police|999|crime\s+ref(?:erence)?|crime\s+number|"
    r"attending\s+officer|PC\s+|DC\s+|DS\s+|DI\s+|criminal\s+investigation|"
    r"arrested|CCTV|statement\s+to\s+police|reported\s+to\s+police)\b",
    re.IGNORECASE,
)
_CRIME_REF_RE = re.compile(
    r"\b(?:crime\s+(?:ref(?:erence)?|number|no\.?)\s*:?\s*\d+|"
    r"CAD\s+\d+|\d{2}/\d+/\d+|URN\s+\d+)\b",
    re.IGNORECASE,
)

_ABUSE_KEYWORDS_RE = re.compile(
    r"\b(?:physical|verbal|emotional|psychological|sexual|financial|"
    r"coercive|controlling|harassment|stalking|threats|intimidation|"
    r"isolation)\b",
    re.IGNORECASE,
)

_FEAR_IMPACT_RE = re.compile(
    r"\b(?:fear(?:ful)?|afraid|terrified|impact|ongoing|continues?|"
    r"pattern|wider|history|background|since separation|since\s+he|since\s+she|"
    r"PTSD|anxiety|depression|trauma)\b",
    re.IGNORECASE,
)

_ADVICE_HEADING_RE = re.compile(
    r"^(?:"
    r"Non-Molestation Order:|Prohibited Steps Order:|Child Arrangements Order:|"
    r"Occupation Order:|Specific Issue Order:|Legal Aid:?|Costs:?|"
    r"What Does (?:A|An) .+\?|Who Can Apply For .+\?|"
    r"Eligibility To Apply For .+|Can The Application Be Made Without Notice\?|"
    r"How Long (?:Will|Can) .+\?|What Happens If Someone Breaches The Order\?"
    r")$",
    re.IGNORECASE,
)

_MAX_BODY_LEFT_INDENT_EMU = 457200

_SECTION_HEADINGS = {
    "your instructions",
    "our advice",
    "your matter with us",
    "duration of the case",
    "action plan",
    "your responsibilities",
    "our responsibilities",
    "fees & costs",
    "fees and costs",
    "counsel",
    "supervision of your matter",
    "complaints procedure",
    "summary of harm and protective concerns",
}

_HEADER_DATE_RE = letter_checks.HEADER_DATE_RE
_parse_header_date = letter_checks.parse_header_date


def check_run_fonts_explicit(doc, result: LintResult) -> None:
    letter_checks.check_run_fonts_explicit(doc, result, code="P017")


def check_header_date_current(paragraphs: list, result: LintResult, *, anchor_date=None) -> None:
    letter_checks.check_header_date_current(
        [p.text.strip() for p in paragraphs], result,
        code="P012", label="Client care letter",
        final_hearing_date=anchor_date, cap_days=7 if anchor_date else None,
    )


def _print_result(result: LintResult, *, use_json: bool) -> None:
    letter_checks.print_result(result, use_json=use_json)


@dataclass
class LintIssue:
    code: str
    severity: str
    message: str
    location: str = ""


@dataclass
class LintResult:
    path: str
    issues: List[LintIssue] = field(default_factory=list)

    def add(self, code: str, severity: str, message: str, location: str = "") -> None:
        self.issues.append(LintIssue(code, severity, message, location))

    @property
    def errors(self) -> int:
        return sum(1 for i in self.issues if i.severity == "error")

    @property
    def warnings(self) -> int:
        return sum(1 for i in self.issues if i.severity == "warning")

    def passed(self) -> bool:
        return self.errors == 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "passed": self.passed(),
            "errors": self.errors,
            "warnings": self.warnings,
            "issues": [
                {"code": i.code, "severity": i.severity, "message": i.message, "location": i.location}
                for i in self.issues
            ],
        }


def _is_section_heading(text: str) -> bool:
    return text.strip().lower() in _SECTION_HEADINGS


def _section_text(paragraphs: list, heading: str) -> list[str]:
    inside = False
    texts: list[str] = []
    for para in paragraphs:
        t = para.text.strip()
        if t.lower() == heading.lower():
            inside = True
            continue
        if inside:
            if _is_section_heading(t):
                break
            if t:
                texts.append(t)
    return texts


def _our_reference_value(paragraphs: list) -> str:
    for idx, para in enumerate(paragraphs):
        t = para.text.strip()
        if re.search(r"our\s+ref(erence)?\b", t, re.IGNORECASE):
            if _FIRM_REF_RE.search(t) or _COURT_REF_RE.search(t):
                return t
            if idx + 1 < len(paragraphs):
                return paragraphs[idx + 1].text.strip()
    return ""


def _advice_paragraphs(paragraphs: list) -> list:
    inside = False
    result = []
    for para in paragraphs:
        t = para.text.strip()
        if t.lower() == "our advice":
            inside = True
            continue
        if inside:
            if _is_section_heading(t):
                break
            result.append(para)
    return result


def _instruction_paragraphs(paragraphs: list) -> list:
    inside = False
    result = []
    for para in paragraphs:
        t = para.text.strip()
        if t.lower() == "your instructions":
            inside = True
            continue
        if inside:
            if _is_section_heading(t):
                break
            result.append(para)
    return result


def _non_empty_runs(para: Any) -> list:
    return [run for run in getattr(para, "runs", []) if str(getattr(run, "text", "") or "").strip()]


def _run_font_name(run: Any) -> str:
    return str(getattr(getattr(run, "font", None), "name", "") or "").strip()


def _run_font_size_pt(run: Any) -> Optional[float]:
    size = getattr(getattr(run, "font", None), "size", None)
    if size is None:
        return None
    value = getattr(size, "pt", None)
    return float(value) if value is not None else None


def _runs_are_explicit_font(
    para: Any,
    *,
    font_name: str,
    size_pt: float,
    bold: bool,
) -> bool:
    runs = _non_empty_runs(para)
    if not runs:
        return False
    expected_font = font_name.lower()
    for run in runs:
        if bool(getattr(run, "bold", False)) is not bold:
            return False
        if _run_font_name(run).lower() != expected_font:
            return False
        size = _run_font_size_pt(run)
        if size is None or abs(size - size_pt) > 0.1:
            return False
    return True


def _style_chain(style: Any) -> list:
    chain = []
    current = style
    seen = set()
    while current is not None and id(current) not in seen:
        chain.append(current)
        seen.add(id(current))
        current = getattr(current, "base_style", None)
    return chain


def _effective_alignment(para: Any) -> Any:
    value = getattr(para, "alignment", None)
    if value is not None:
        return value
    for style in _style_chain(getattr(para, "style", None)):
        paragraph_format = getattr(style, "paragraph_format", None)
        value = getattr(paragraph_format, "alignment", None)
        if value is not None:
            return value
    return None


def _effective_left_indent_emu(para: Any) -> Optional[int]:
    paragraph_format = getattr(para, "paragraph_format", None)
    value = getattr(paragraph_format, "left_indent", None)
    if value is not None:
        return int(value)
    for style in _style_chain(getattr(para, "style", None)):
        paragraph_format = getattr(style, "paragraph_format", None)
        value = getattr(paragraph_format, "left_indent", None)
        if value is not None:
            return int(value)
    return None


def _document_xml(doc) -> str:
    parts: list[str] = []
    try:
        parts.append(doc.element.xml)
    except Exception:
        pass
    try:
        for section in doc.sections:
            for hf in (
                section.header, section.footer,
                section.first_page_header, section.first_page_footer,
                section.even_page_header, section.even_page_footer,
            ):
                try:
                    parts.append(hf._element.xml)
                except Exception:
                    continue
    except Exception:
        pass
    return "\n".join(p for p in parts if p)


def _reconstructed_text(xml: str) -> str:
    import html

    return "".join(html.unescape(m) for m in _WT_RE.findall(xml))


def check_placeholders(doc, result: LintResult) -> None:
    xml = _reconstructed_text(_document_xml(doc))
    seen: set[str] = set()
    for ph in _PLACEHOLDER_RE.findall(xml):
        if ph not in seen:
            seen.add(ph)
            result.add("P001", "error", f"Unresolved placeholder: {ph}")
    for field_name in _MERGEFIELD_RE.findall(xml):
        token = f"MERGEFIELD {field_name}"
        if token not in seen:
            seen.add(token)
            result.add("P015", "error", f"Unresolved Word merge field: {field_name}")


def check_salutation_not_doubled(paragraphs: list, result: LintResult) -> None:
    for para in paragraphs:
        text = para.text.strip()
        if re.match(r"^Dear\s+Dear\b", text, flags=re.IGNORECASE):
            result.add(
                "P018", "error",
                "Salutation is doubled ('Dear Dear ...') — ClientSalutation must be the name only, not include the word 'Dear'.",
            )
            break


def check_our_reference(paragraphs: list, result: LintResult) -> None:
    ref_val = _our_reference_value(paragraphs)
    if not ref_val:
        return
    if _COURT_REF_RE.search(ref_val):
        result.add(
            "P002", "error",
            "Our Reference appears to be a court reference, not the firm reference. "
            "Use the CaseForge internal reference from the Notice of Acting (e.g. 260515/02FL).",
            ref_val[:80],
        )
    elif not _FIRM_REF_RE.search(ref_val) and not _PLACEHOLDER_RE.search(ref_val):
        result.add(
            "P002", "warning",
            "Our Reference value does not match the expected firm reference format (YYMMDD/NNxx). "
            "Verify it is the CaseForge internal reference, not a court/LAA number.",
            ref_val[:80],
        )


def check_instruction_tense(paragraphs: list, result: LintResult) -> None:
    instr_texts = _section_text(paragraphs, "Your Instructions")
    for text in instr_texts:
        for pattern, hint in _PRESENT_TENSE_PATTERNS:
            if pattern.search(text):
                result.add(
                    "P003", "error",
                    f"Present-tense instruction wording found — use past tense. ({hint})",
                    text[:80],
                )


def check_instruction_structure(paragraphs: list, result: LintResult) -> None:
    instr_texts = _section_text(paragraphs, "Your Instructions")
    if not instr_texts:
        return

    full_text = " ".join(instr_texts)

    date_re = re.compile(
        r"\b\d{1,2}(?:st|nd|rd|th)?\s+[A-Z][a-z]+\s+\d{4}|\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\b\d{4}-\d{2}-\d{2}",
        re.IGNORECASE,
    )
    first_three = " ".join(instr_texts[:3])
    if not date_re.search(first_three):
        result.add(
            "P004", "warning",
            "Instructions section does not appear to open with a dated incident. "
            "Paragraph 1 should lead with the most recent incident (date + summary).",
        )

    if _POLICE_KEYWORDS_RE.search(full_text) and not _CRIME_REF_RE.search(full_text):
        result.add(
            "P005", "warning",
            "Police involvement is mentioned but no crime/CAD reference number was found. "
            "Include the crime reference in paragraph 1 if one was given.",
        )

    abuse_matches = _ABUSE_KEYWORDS_RE.findall(full_text)
    unique_themes = {m.lower() for m in abuse_matches}
    if len(unique_themes) < 2:
        result.add(
            "P007", "warning",
            "Instructions section contains fewer than 2 abuse/control theme keywords. "
            "Paragraph 2 should be a quickfire list of abuse/control themes.",
        )

    if not _FEAR_IMPACT_RE.search(full_text):
        result.add(
            "P008", "warning",
            "Instructions section does not appear to contain a wider-pattern or fear/impact paragraph. "
            "Paragraph 3 should cover the ongoing pattern, fear, and impact on the client.",
        )


def check_advice_bold_headings(paragraphs: list, result: LintResult) -> None:
    advice_paras = _advice_paragraphs(paragraphs)
    if not advice_paras:
        return
    for para in advice_paras:
        t = para.text.strip()
        if not t:
            continue
        is_likely_heading = (
            len(t) < 100
            and _ADVICE_HEADING_RE.search(t) is not None
        )
        if is_likely_heading:
            if not _runs_are_explicit_font(para, font_name="Arial", size_pt=12.0, bold=True):
                result.add(
                    "P006", "error",
                    f'Our Advice subheading is not explicit Arial bold 12pt: "{t}"',
                    t[:80],
                )


def check_advice_not_empty(paragraphs: list, result: LintResult) -> None:
    advice_paras = _advice_paragraphs(paragraphs)
    non_empty = [p.text.strip() for p in advice_paras if p.text.strip()]
    if not non_empty:
        result.add("P009", "error", "Our Advice section is empty — has not been drafted.")
    elif all(_PLACEHOLDER_RE.match(t) for t in non_empty):
        result.add("P009", "error", "Our Advice section contains only placeholders — has not been filled in.")


def check_section_spacing(paragraphs: list, result: LintResult) -> None:
    for idx, para in enumerate(paragraphs):
        if _is_section_heading(para.text.strip()) and idx >= 2:
            if not paragraphs[idx - 1].text.strip() and not paragraphs[idx - 2].text.strip():
                result.add(
                    "P010", "info",
                    f'Double blank line before section heading "{para.text.strip()}" — may cause inconsistent spacing.',
                )


def check_address_block(paragraphs: list, result: LintResult) -> None:
    if not paragraphs:
        return
    email_idx = None
    for idx, para in enumerate(paragraphs[:15]):
        if para.text.strip().lower().startswith("email:"):
            email_idx = idx
            break
    if email_idx is None or email_idx < 2:
        return
    region = [p.text.strip() for p in paragraphs[1 : email_idx - 1]]
    if not region:
        return
    non_blank_idx = [i for i, t in enumerate(region) if t]
    if not non_blank_idx:
        return
    last_filled = max(non_blank_idx)
    if any(not region[i] for i in range(last_filled)):
        result.add(
            "P016", "error",
            "Address block has a blank line between filled address lines. "
            "An address does not need all 4 lines — compact it instead of leaving a gap.",
        )
    if len(non_blank_idx) < 2:
        result.add(
            "P016", "error",
            "Address block has fewer than 2 filled lines — needs at least a street/door line and a postcode line.",
        )
    combined = " ".join(t for t in region if t)
    if not _POSTCODE_RE.search(combined):
        result.add("P016", "warning", "Address block does not appear to contain a UK postcode.", combined[:80])


def check_compact_header_and_advice_spacing(paragraphs: list, result: LintResult) -> None:
    header_paras = []
    for para in paragraphs[:30]:
        text = para.text.strip()
        if text.lower().startswith("dear "):
            break
        header_paras.append(para)

    consecutive_blanks = 0
    for para in header_paras:
        if not para.text.strip():
            consecutive_blanks += 1
            if consecutive_blanks > 1:
                result.add(
                    "P013",
                    "error",
                    "Header has double blank spacing before the salutation. Use one normal blank/line space only.",
                )
                break
        else:
            consecutive_blanks = 0

    email_index = None
    reference_index = None
    for idx, para in enumerate(header_paras):
        text = para.text.strip().lower()
        if email_index is None and text.startswith("email:"):
            email_index = idx
            continue
        if email_index is not None and re.search(r"our\s+ref(erence)?\b", text):
            reference_index = idx
            break
    if email_index is not None and reference_index is not None:
        blanks_between = sum(1 for para in header_paras[email_index + 1 : reference_index] if not para.text.strip())
        if blanks_between:
            result.add(
                "P013",
                "error",
                "Header has a blank paragraph between the email line and Our Reference. Keep that block compact.",
            )

    for para in _advice_paragraphs(paragraphs):
        if not para.text.strip():
            result.add(
                "P013",
                "error",
                "Our Advice section contains a blank paragraph. Keep advice headings and body text compact.",
            )
            return

    for para in _instruction_paragraphs(paragraphs):
        if not para.text.strip():
            result.add(
                "P013",
                "error",
                "Your Instructions section contains a blank paragraph between prose paragraphs "
                "(commonly caused by passing ClientInstructions as a single '\\n\\n'-joined string "
                "instead of a list of paragraph strings). Remove the blank paragraph or rebuild "
                "ClientInstructions as a list.",
            )
            return


def check_body_left_aligned(paragraphs: list, result: LintResult) -> None:
    try:
        from docx.enum.text import WD_ALIGN_PARAGRAPH
    except Exception:
        WD_ALIGN_PARAGRAPH = None

    for para in paragraphs:
        text = para.text.strip()
        if not text or _is_section_heading(text):
            continue
        if text.startswith("{{") and text.endswith("}}"):
            continue
        alignment = _effective_alignment(para)
        if WD_ALIGN_PARAGRAPH is not None and alignment == WD_ALIGN_PARAGRAPH.CENTER:
            result.add(
                "P011",
                "error",
                "Body paragraph is centred. CCL body text must be left-aligned.",
                text[:80],
            )
            continue
        left_indent = _effective_left_indent_emu(para)
        if left_indent is not None and left_indent > _MAX_BODY_LEFT_INDENT_EMU:
            result.add(
                "P011",
                "error",
                "Body paragraph has excessive left indent. CCL body text must start at the left margin.",
                text[:80],
            )


def check_signature_and_closing_fonts(paragraphs: list, result: LintResult) -> None:
    for para in paragraphs:
        text = para.text.strip()
        if text == SIGNATURE_MARK:
            if not _runs_are_explicit_font(para, font_name="Cochocib Script Latin Pro", size_pt=24.0, bold=True):
                result.add(
                    "P014",
                    "error",
                    "Signature mark must be explicit Cochocib Script Latin Pro bold 24pt.",
                    text,
                )
        elif text == FIRM_NAME or text.startswith("ENC:"):
            if not _runs_are_explicit_font(para, font_name="Arial", size_pt=12.0, bold=True):
                result.add(
                    "P014",
                    "error",
                    "Closing/enclosure block must be explicit Arial bold 12pt.",
                    text[:80],
                )


def lint_file(path: Path, *, anchor_date=None) -> LintResult:
    result = LintResult(str(path))
    try:
        from docx import Document
    except ImportError:
        result.add("SETUP", "error", "python-docx not installed. Run: pip install python-docx")
        return result

    try:
        doc = Document(str(path))
    except Exception as exc:
        result.add("PARSE", "error", f"Could not open file: {exc}")
        return result

    paras = doc.paragraphs
    if not paras:
        result.add("PARSE", "error", "Document has no paragraphs — may be corrupt or empty.")
        return result

    if not letter_kinds.check_declared_kind(
        [p.text.strip() for p in paras], "opening", result, location=path.name
    ):
        return result

    check_placeholders(doc, result)
    check_address_block(paras, result)
    check_salutation_not_doubled(paras, result)
    check_our_reference(paras, result)
    check_instruction_tense(paras, result)
    check_instruction_structure(paras, result)
    check_advice_bold_headings(paras, result)
    check_advice_not_empty(paras, result)
    check_section_spacing(paras, result)
    check_compact_header_and_advice_spacing(paras, result)
    check_body_left_aligned(paras, result)
    check_header_date_current(paras, result, anchor_date=anchor_date)
    check_signature_and_closing_fonts(paras, result)
    check_run_fonts_explicit(doc, result)

    return result


def lint_dir(directory: Path) -> list[LintResult]:
    results = []
    for path in sorted(directory.rglob("*.docx")):
        if path.name.startswith("~$"):
            continue
        if letter_kinds.match_filename("opening", path.name):
            results.append(lint_file(path))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Lint an opening client care letter .docx for format and policy compliance."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--file", type=Path, help="Path to a single .docx file to lint.")
    group.add_argument("--dir", type=Path, help="Directory to scan for client care letter .docx files.")
    parser.add_argument("--json", action="store_true", help="Output results as JSON.")
    args = parser.parse_args()

    if args.file:
        results = [lint_file(args.file.resolve())]
    else:
        results = lint_dir(args.dir.resolve())
        if not results:
            print("No client care letter .docx files found in the specified directory.", file=sys.stderr)
            return 0

    for result in results:
        _print_result(result, use_json=args.json)

    any_fail = any(not r.passed() for r in results)
    return 1 if any_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
