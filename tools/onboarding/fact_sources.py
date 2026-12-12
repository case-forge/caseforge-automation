from __future__ import annotations

import hashlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from onboarding import intro_children

SOURCES = ("intro", "statement", "fl401")
DATE_FIELDS = ("relationship_start", "relationship_end", "marriage_date", "divorce_date")
FIELDS = ("child", *DATE_FIELDS)

_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_APOS = "'‘’ʼ`"
_DASH = "-‐‑‒–—−"


@dataclass(frozen=True)
class SourceFact:
    field: str
    value: str
    source: str
    evidence: str
    location: str
    dob: str = ""
    sex: str = ""

    @property
    def evidence_id(self) -> str:
        return hashlib.sha1(f"{self.source}|{self.location}|{self.evidence}".encode()).hexdigest()[:8]


def _norm(text: Any) -> str:
    out = re.sub(rf"[{re.escape(_APOS)}]", "'", str(text or ""))
    out = re.sub(rf"[{re.escape(_DASH)}]", "-", out)
    return re.sub(r"\s+", " ", out).strip().lower()


def is_pr_name(name: Any) -> bool:
    text = str(name or "").strip()
    return bool(intro_children.is_marker_name(text) or re.fullmatch(r"(?i)p\.?\s?r\.?\s*\d*", text))


def partial_iso(text: Any) -> str:
    flat = " ".join(str(text or "").replace(",", " ").split())
    if not flat:
        return ""
    if re.fullmatch(r"(?:19|20)\d{2}", flat):
        return flat
    found = re.fullmatch(r"(?:19|20)\d{2}-(\d{2})(?:-(\d{2}))?", flat)
    if found:
        return flat
    found = re.fullmatch(r"(\d{1,2})\s*[./-]\s*((?:19|20)\d{2})", flat)
    if found and 1 <= int(found.group(1)) <= 12:
        return f"{found.group(2)}-{int(found.group(1)):02d}"
    found = re.fullmatch(r"(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*((?:19|20)\d{2})", flat)
    if found and 1 <= int(found.group(2)) <= 12 and 1 <= int(found.group(1)) <= 31:
        return f"{found.group(3)}-{int(found.group(2)):02d}-{int(found.group(1)):02d}"
    found = re.fullmatch(r"(?:(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?)?([A-Za-z]{3,9})\.?\s+((?:19|20)\d{2})", flat)
    if found and found.group(2)[:3].lower() in _MONTHS:
        month = _MONTHS[found.group(2)[:3].lower()]
        return f"{found.group(3)}-{month:02d}" + (f"-{int(found.group(1)):02d}" if found.group(1) else "")
    return ""


def specificity(text: Any) -> int:
    iso = partial_iso(text)
    return 0 if not iso else iso.count("-") + 1


def split_name(full: str) -> tuple[str, str, str]:
    words = str(full or "").split()
    if not words:
        return "", "", ""
    if len(words) == 1:
        return words[0], "", ""
    return words[0], " ".join(words[1:-1]), words[-1]


def verify(fact: SourceFact, source_text: str) -> bool:
    if fact.field not in FIELDS or fact.source not in SOURCES or not fact.value.strip() or not fact.evidence.strip():
        return False
    if _norm(fact.evidence) not in _norm(source_text):
        return False
    return _norm(fact.value) in _norm(fact.evidence)


class Gathered:

    def __init__(self) -> None:
        self.facts: list[SourceFact] = []
        self.unverified = 0
        self.pr_source_children = 0

    def add(self, fact: SourceFact, source_text: str) -> None:
        if fact.field == "child" and is_pr_name(fact.value):
            self.pr_source_children += 1
            return
        if verify(fact, source_text):
            self.facts.append(fact)
        else:
            self.unverified += 1



_INTRO_DATE_LABELS = (
    ("relationship_start", r"(?:RELATIONSHIP\s+START(?:ED)?(?:\s+DATE)?|DATE\s+RELATIONSHIP\s+STARTED|DATE\s+OF\s+RELATIONSHIP\s+START)"),
    ("relationship_end", r"(?:RELATIONSHIP\s+END(?:ED)?(?:\s+DATE)?|DATE\s+RELATIONSHIP\s+ENDED|DATE\s+OF\s+SEPARATION|SEPARATION\s+DATE)"),
    ("marriage_date", r"(?:DATE\s+OF\s+MARRIAGE|MARRIAGE\s+DATE|MARRIED\s+ON|DATE\s+MARRIED)"),
    ("divorce_date", r"(?:DATE\s+OF\s+DIVORCE|DIVORCE\s+DATE|DIVORCED\s+ON|DECREE\s+ABSOLUTE(?:\s+DATE)?)"),
)


def intro_facts(text: str) -> Gathered:
    out = Gathered()
    flat = re.sub(r"[ \t ]+", " ", str(text or ""))
    for number, child in enumerate(intro_children.parse(flat), 1):
        name = child.get("name") or ""
        quote = name if name and name.lower() in flat.lower() else ""
        if not quote:
            hit = re.search(re.escape(name), flat, re.IGNORECASE) if name else None
            quote = hit.group(0) if hit else ""
        if is_pr_name(name):
            out.pr_source_children += 1
            continue
        out.add(SourceFact("child", name, "intro", quote, f"CHILDREN line, child {number}", child.get("dob") or "", _sex(child.get("gender"))), flat)
    for fld, label in _INTRO_DATE_LABELS:
        found = re.search(rf"(?im)\b{label}\s*[:\-]\s*(?P<v>[^\n]{{2,40}})", flat)
        if found:
            value = found.group("v").strip(" .")
            out.add(SourceFact(fld, value, "intro", value, "intro date line"), flat)
    return out


def _sex(word: Any) -> str:
    w = str(word or "").strip().lower()
    return {"m": "Male", "male": "Male", "boy": "Male", "f": "Female", "female": "Female", "girl": "Female"}.get(w, "")



_STATEMENT_FIELDS = {"child": "child", "relationship_start": "relationship_start", "relationship_end": "relationship_end", "marriage_date": "marriage_date", "divorce_date": "divorce_date"}


def statement_facts(facts: Sequence[Any], paragraphs: Sequence[tuple[int, str]]) -> Gathered:
    out = Gathered()
    for f in facts:
        fld = _STATEMENT_FIELDS.get(getattr(f, "type", ""))
        if not fld or not 0 <= getattr(f, "para", -1) < len(paragraphs):
            continue
        para_text = paragraphs[f.para][1]
        dob = ""
        if fld == "child":
            dates = [partial_iso(m.group(0)) for m in intro_children._DATE_RE.finditer(f.evidence)]
            dates = [d for d in dates if d.count("-") == 2]
            dob = dates[0] if len(dates) == 1 else ""
        out.add(SourceFact(fld, f.value, "statement", f.evidence, f"paragraph {f.para + 1}", dob), para_text)
    return out



_REL_START = "4.2 When did your relationship start and when did it end? Start"
_REL_END = "4.2 When did your relationship start and when did it end? End"
_WEDDING = "4.3 If you are or were previously married or in a civil partnership with the respondent, what date was your wedding or civil ceremony?"
_CHILD_NAME = "5.2 Child's full name"
_CHILD_DOB = "5.2 Child's date of birth"


def _written_date(values: Mapping[str, Any], prefix: str) -> str:
    parts = [str(values.get(f"{prefix} {p}") or "").strip() for p in ("DD", "MM", "YYYY")]
    day, month, year = parts
    if not year:
        return ""
    return "/".join(p for p in (day, month, year) if p) if month else year


def fl401_facts_from_values(values: Mapping[str, Any]) -> Gathered:
    out = Gathered()
    lines = [f"{k}: {v}" for k, v in values.items() if str(v or "").strip()]
    dates = {
        "relationship_start": (_written_date(values, _REL_START + " -"), "4.2 Start"),
        "relationship_end": (_written_date(values, _REL_END + " -"), "4.2 End"),
        "marriage_date": (_written_date(values, _WEDDING), "4.3 wedding or civil ceremony"),
    }
    lines += [f"{loc}: {val}" for val, loc in dates.values() if val]
    text = "\n".join(lines)
    for fld, (val, loc) in dates.items():
        if val:
            out.add(SourceFact(fld, val, "fl401", val, loc), text)
    for number in range(1, 5):
        name = " ".join(str(values.get(f"{_CHILD_NAME} {number}") or "").split())
        if not name:
            continue
        dob_text = str(values.get(f"{_CHILD_DOB} {number}") or "").strip()
        iso = partial_iso(dob_text)
        out.add(SourceFact("child", name, "fl401", name, f"5.2 child {number}", iso if iso.count("-") == 2 else ""), text)
    return out


def fl401_facts(path: Path) -> Gathered:
    from documents import fill_fl401_pdf

    path = Path(path)
    if path.suffix.lower() == ".docx":
        values, _extracted = fill_fl401_pdf.updates_from_docx(path)
    else:
        values = fill_fl401_pdf.pdf_values(path)
    return fl401_facts_from_values(values)
