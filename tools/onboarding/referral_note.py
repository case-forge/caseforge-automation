from __future__ import annotations

import re

_CUT_MARKERS = re.compile(
    r"(kind regards|best wishes|e-?mail from:|\bfrom:\s.{0,80}\bsent:|referral partner|referralpartner\.org\.uk|"
    r"patron\s*:\s*example|download our new referral app|if you have received this e-?mail in error|"
    r"direct line\s*:|direct mobile\s*:|email disclaimer|consider our environment|"
    r"[A-Z][a-z]+ [A-Z][a-z]+\s+(?:specialist domestic abuse advocate|head of operations))",
    re.IGNORECASE,
)
_RESTATEMENT = re.compile(
    r"(case number\s*:|hearing date\s*:|hearing on\b|hearing time\s*:|documents? (?:attached|enclosed|for personal service)|"
    r"please find attached|referral text\s*:|enclosed\s*:|\bthe documents? attached\b|"
    r"referral from example family law|the referral is for personal service|notice of acting|\btime\s*:|01632\s?960010|01632\s?960011|01632\s?960012|"
    r"referrer contact|no applicant/respondent dob|contact person\s*:|referral (?:contact|coordinator)\s*:|domestic abuse advocate\s*:)",
    re.IGNORECASE,
)
_ENCLOSURE_ITEM = re.compile(
    r"\W*(?:c100|c1a|fl40\d|no(?:n)?-? ?molestation order|prohibited steps order|applicant.s statement|application bundle|"
    r"notice of proceedings|privacy notice|information)\b.{0,60}",
    re.IGNORECASE,
)
_NOTHING = re.compile(r"(n/?a|none|nil|not provided|-+)\.?", re.IGNORECASE)
MAX_NOTE_CHARS = 1000


def clean_referral_note(text: object) -> str:
    value = " ".join(str(text or "").split())
    value = re.sub(r"^(notes?|referral notes?|further info(?:rmation)?)\s*:\s*", "", value, flags=re.IGNORECASE)
    cut = _CUT_MARKERS.search(value)
    if cut:
        value = value[: cut.start()]
    value = re.sub(r"\b(Mr|Mrs|Ms|Miss|Dr)\.\s", lambda m: m.group(1) + "\u00a0", value)
    sentences = [x.replace("\u00a0", " ") for x in re.split(r"(?<![0-9])(?<=[.!?])\s+", value.strip())]
    kept = [s for s in sentences if s and not _RESTATEMENT.search(s) and not _ENCLOSURE_ITEM.fullmatch(s)]
    value = " ".join(kept).strip(" ;,-")
    if _NOTHING.fullmatch(value):
        return ""
    if len(value) > MAX_NOTE_CHARS:
        value = value[:MAX_NOTE_CHARS].rsplit(" ", 1)[0].rstrip(" ;,-") + "..."
    return value
