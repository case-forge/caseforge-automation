from __future__ import annotations

import re

FINANCE_EVIDENCE_RE = re.compile(
    r"\b(?:finance|financial|bank(?:ing)?|bank statement|statement of account|"
    r"payslips?|pay slips?|wage slips?|salary|income|outgoings|universal credit|"
    r"benefits?|benefit letter|esa|pip|dla|housing benefit|tax credits?|hmrc|"
    r"self assessment|accounts?|rent|tenancy|mortgage|utility bills?|council tax)\b",
    re.IGNORECASE,
)
FINANCE_COMPACT_RE = re.compile(
    r"(?:bank|mortg\w*|mortgage|credit ?card|savings|current account|loan|account|card)[\s-]*(?:statements?|stmts?)"
    r"|\bstmts?\b|\bp ?60\b|\bp ?45\b|pay ?slips?|\bbank ?(?:statement|stmt)s?",
    re.IGNORECASE,
)
FINANCE_BANK_NAME_RE = re.compile(
    r"\b(?:b(?:ar)?cl(?:ay|ey)s?(?:card)?|barclay\w*|hsbc|lloyds?|nat ?west|rbs|royal bank|santander|halifax|"
    r"nationwide|tsb|monzo|starling|metro bank|first direct|virgin money|clydesdale|yorkshire bank|"
    r"bank of scotland|post office money|paypal|revolut|credit union|capital one|amex|american express|"
    r"mbna|tesco bank|sainsbury'?s bank|building society|skipton|co-?operative bank|coop bank|"
    r"atom bank|ulster bank)\b",
    re.IGNORECASE,
)
PROPERTY_EVIDENCE_RE = re.compile(
    r"\b(?:title deeds?|land registry|title register|official copy of (?:the )?register|tr ?1|deeds|"
    r"proof of ownership|property ownership)\b",
    re.IGNORECASE,
)
_MONTH_WORD = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
    r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
FINANCE_MONTH_LEAF_RE = re.compile(rf"^\s*{_MONTH_WORD}\b[\w\s.,\-\u2013()]*$", re.IGNORECASE)
FINANCE_ACCOUNT_FOLDER_RE = re.compile(r"^[A-Za-z][A-Za-z&' .\-]*\s+(?:x{2,}|\*{2,})?(\d{4,6})$", re.IGNORECASE)


def _normalise_space(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def is_finance_evidence_name(path: str) -> bool:
    key = _normalise_space(str(path or "").replace("/", " ").replace("_", " "))
    if FINANCE_EVIDENCE_RE.search(key) or FINANCE_COMPACT_RE.search(key) or FINANCE_BANK_NAME_RE.search(key) or PROPERTY_EVIDENCE_RE.search(key):
        return True
    return _is_account_folder_of_months(str(path or ""))


def _is_account_folder_of_months(path: str) -> bool:
    parts = [p for p in str(path or "").replace("\\", "/").split("/") if p.strip()]
    if len(parts) < 2:
        return False
    if not FINANCE_MONTH_LEAF_RE.match(parts[-1].rsplit(".", 1)[0]):
        return False
    for folder in parts[:-1]:
        match = FINANCE_ACCOUNT_FOLDER_RE.match(folder.strip())
        if match and not re.fullmatch(r"(?:19|20)\d{2}", match.group(1)):
            return True
    return False
