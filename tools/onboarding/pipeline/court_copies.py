from __future__ import annotations

import re
from collections import Counter

_CASE_NUMBER_RE = re.compile(
    r"\b[A-Z]{2}\d{2}[A-Z]\d{5}\b|\b\d{1,2}[A-Z]{2}\d{5,6}\b|\bcase\s+(?:no\.?|number)\s*[:.]?\s*[A-Z0-9]*\d{4,}", re.I
)
_ISSUE_TEXT_RE = re.compile(
    r"\bsealed\s+(?:by|with|on)\b|\bseal\s+of\s+the\s+court\b|\bdate\s+(?:of\s+)?issue\b|\bissued\s+(?:on|by|at)\b"
    r"|\bthe\s+court\s+(?:has\s+)?(?:sealed|issued)\b|\bclaim\s+(?:no\.?|number)\s*[:.]?\s*[A-Z0-9]*\d{4,}",
    re.I,
)
_ISSUE_NAME_RE = re.compile(r"\b(?:sealed|issued|stamped)\b", re.I)
_OWN_NAME_RE = re.compile(
    r"(?:^|[.\-_ ])ws\d*(?:[.\-_ ]|$)|witness[\s._-]*statement|\bstatement\b|notice[\s._-]*of[\s._-]*acting|\bnoa\b"
    r"|\bc100\b|\bc1a\b|\bfl40[13]\b|\bc8\b|draft[\s._-]*(?:nmo|oo|pso|order)",
    re.I,
)
SIMILAR_SHARE = 0.9
_MIN_WORDS = 30


def issue_marker(text: str = "", name: str = "") -> str:
    found = _ISSUE_NAME_RE.search(name)
    if found:
        return f"its name says {found.group(0).lower()}"
    if _CASE_NUMBER_RE.search(text or ""):
        return "its text carries a case or claim number"
    if _ISSUE_TEXT_RE.search(text or ""):
        return "its text carries the court's issue wording"
    return ""


def own_paper_by_name(name: str) -> bool:
    return bool(_OWN_NAME_RE.search(name))


def _words(text: str) -> Counter:
    return Counter(re.findall(r"[a-z0-9]+", (text or "").lower()))


def similar(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    big = max(sum(wa.values()), sum(wb.values()))
    if big < _MIN_WORDS:
        return False
    return sum((wa & wb).values()) / big >= SIMILAR_SHARE


def verdict(name: str, text: str, soft_copies: list[str]) -> tuple[bool, str]:
    marker = issue_marker(text, name)
    if marker:
        return True, marker
    if own_paper_by_name(name):
        return False, "named as one of our own papers and nothing shows the court issued it"
    if text and any(similar(text, s) for s in soft_copies if s):
        return False, "its text matches one of our own documents and nothing shows the court issued it"
    return True, "not one of our own papers"

