from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping

EDIT_CLIENT, EDIT_STANDARD, EDIT_LOCKED = "client", "standard", "locked"
EDIT_KINDS = (EDIT_CLIENT, EDIT_STANDARD, EDIT_LOCKED)

PARAGRAPH_MAX = 4000
DETAIL_MAX = 200
ANSWER_MAX = 2000
NAME_MAX = 120
MAX_PARAGRAPH_CHANGES = 200
MAX_DETAIL_CHANGES = 60
MAX_ANSWERS = 10
BODY_KEYS = frozenset({"paragraphs", "details", "answers", "typed_name"})

_WS = "\t\n\v\f\r \u00a0\u1680" + "".join(chr(c) for c in range(0x2000, 0x200B)) + "\u2028\u2029\u202f\u205f\u3000\ufeff"
_WS_CLASS = f"[{_WS}]"
_NOT_LINE = "[^\\n\\r\\u2028\\u2029]"


def _js(pattern: str) -> str:
    return pattern.replace("\\s", _WS_CLASS).replace("<DOT>", _NOT_LINE)


def strip(text: str) -> str:
    return text.strip(_WS)


_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_I, _G = re.ASCII | re.IGNORECASE, re.ASCII


def _escape(value: str) -> str:
    return re.sub(r"[.*+?^${}()|[\]\\]", lambda m: "\\" + m.group(0), value)


def _detectors(cfg: Mapping[str, Any]) -> list[dict[str, Any]]:
    names = [n for n in (cfg.get("names") or []) if n]
    work = [n for n in (cfg.get("occupations") or []) if n]
    d: list[dict[str, Any]] = [
        {"kind": "withheld", "label": "Address", "re": re.compile(r"\baddress withheld\b", _I)},
        {"kind": "address", "label": "Your address", "group": 1, "re": re.compile(_js(r"^I, [^,]+?,? (?:of|live at|lives at) (<DOT>+?)(?=,? (?:do|will) say as follows)"), _G)},
        {"kind": "name", "label": "Your name", "group": 1, "re": re.compile(_js(r"^I, ([^,]+?)(?=,? (?:of|live at|lives at) )"), _G)},
        {"kind": "address", "label": "Address", "re": re.compile(r"\[[^\]]*address[^\]]*\]", _I)},
        {"kind": "ref", "label": "Crime reference", "re": re.compile(r"\b[A-Z]{2}/\d{6}/\d{2}\b", _G)},
        {"kind": "ref", "label": "Crime reference", "group": 1, "re": re.compile(_js(r"CRIME REF:?\s*[–-]?\s*(\d{8,14})"), _I)},
        {"kind": "dob", "label": "Date of birth", "re": re.compile(r"\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b", _G)},
        {"kind": "date", "label": "Date", "re": re.compile(rf"\b{_DAY}(?: of)? (?:{_MONTHS}) \d{{4}}\b", _G)},
        {"kind": "date", "label": "Date", "re": re.compile(rf"\b(?:{_MONTHS}) \d{{4}}\b", _G)},
        {"kind": "date", "label": "Date", "re": re.compile(rf"\b{_DAY} (?:{_MONTHS})\b", _G)},
        {"kind": "date", "label": "Year", "re": re.compile(r"(?<!\bAct )\b(?:19|20)\d{2}\b", _I)},
        {"kind": "order", "label": "Order asked for", "re": re.compile(r"\b(?:non-molestation order|prohibited steps order|occupation order|child arrangements order|NMO|PSO)\b", _I)},
        {"kind": "rel", "label": "The relationship: change it if you were married", "re": re.compile(r"\b(?:intimate relationship(?: for a significant \w+(?: of time)?)?|IR(?: for a significant period)?|[Mm]arried|[Mm]arriage|civil partnership)\b", _G)},
        {"kind": "drink", "label": "Drink or drugs", "scope": "respondent", "re": re.compile(r"\b(?:alcoholics?|alcoholism|alcohol|drugs?|drug (?:user|addict)|addicted|addiction|cocaine|cannabis|heroin|substance misuse)\b", _I)},
        {"kind": "work", "label": "Work", "scope": "parties", "re": re.compile(r"\b(?:works?|worked|working|employed)\s+(?:as|at|for|in)\s+[^.,;]+|\b(?:unemployed|self-employed|retired)\b".replace(r"\s", _WS_CLASS), _I)},
    ]
    if names:
        d.append({"kind": "name", "label": "Name", "re": re.compile(r"\b(?:" + "|".join(_escape(n) for n in names) + r")\b", _G)})
    if work:
        d.append({"kind": "work", "label": "Work", "scope": "parties", "re": re.compile(r"\b(?:" + "|".join(_escape(n) for n in work) + r")\b", _I)})
    return d


_SENTENCE = re.compile(_js(r"[^.!?]+(?:[.!?]+|\Z)\s*"), _G)
_ABOUT = re.compile(_js(r"\bRespondent\b|^\s*(?:He|She)\b"), _G)
_MINE = re.compile(r"\b(?:I|my|me)\b", _G)


def _sentences(text: str) -> list[dict[str, Any]]:
    return [{"s": m.start(), "e": m.end(), "about": bool(_ABOUT.search(m.group(0))), "mine": bool(_MINE.search(m.group(0)))} for m in _SENTENCE.finditer(text)]


def detect(text: str, cfg: Mapping[str, Any]) -> list[dict[str, Any]]:
    taken: list[dict[str, Any]] = []
    sent = _sentences(text)
    for d in _detectors(cfg):
        for m in d["re"].finditer(text):
            group = d.get("group", 0)
            s, e = m.start(group), m.end(group)
            if not m.group(group).strip(_WS):
                continue
            if d.get("scope") == "respondent" and not any(x["about"] and x["s"] <= s < x["e"] for x in sent):
                continue
            if d.get("scope") == "parties" and not any((x["about"] or x["mine"]) and x["s"] <= s < x["e"] for x in sent):
                continue
            if not any(s < t["e"] and e > t["s"] for t in taken):
                taken.append({"s": s, "e": e, "kind": d["kind"], "label": d["label"]})
    return sorted(taken, key=lambda r: r["s"])


_DELETE_WORD = re.compile(_js(r"^\s*delete\.?\s*$"), _I)


def is_deleted(text: str) -> bool:
    return not strip(text) or bool(_DELETE_WORD.match(text))


def assemble(doc: Mapping[str, Any], texts: list[str], signature: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"kind": "head", "text": doc["title"]}]
    n = 0
    for i, p in enumerate(doc["paras"]):
        if p.get("lead"):
            out.append({"kind": "lead", "text": strip(texts[i]) or p["text"]})
        elif p.get("kind") == "heading":
            out.append({"kind": "heading", "text": texts[i]})
        elif p.get("kind") == "sub":
            if not is_deleted(texts[i]):
                out.append({"kind": "sub", "label": p.get("label"), "text": strip(texts[i])})
        elif not is_deleted(texts[i]):
            n += 1
            out.append({"kind": "para", "n": n, "text": strip(texts[i])})
    out.append({"kind": "truth", "text": doc["truth"]})
    out.append({"kind": "sign", "text": f"Signed: {signature['name']}      Date: {signature['date']}" if signature else "Signed:      Date:"})
    return out




class Refused(Exception):

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _text(value: Any, limit: int, code: str) -> str:
    if not isinstance(value, str) or len(value) > limit or _CONTROL.search(value):
        raise Refused(code)
    return "".join(c for c in value if unicodedata.category(c) != "Cf" and c not in "\u0085\u2028\u2029")


def lead_edit_allowed(doc: Mapping[str, Any], old: str, new: str) -> bool:
    spans = detect(old, doc)
    withheld = doc.get("addressWithheld") is True or any(r["kind"] == "withheld" for r in spans)
    if not withheld:
        return True
    names = [r for r in spans if r["kind"] == "name"]
    if len(names) != 1:
        return new == old
    r = names[0]
    head, tail = old[: r["s"]], old[r["e"]:]
    if not (new.startswith(head) and new.endswith(tail)) or len(new) < len(head) + len(tail) + 1:
        return False
    middle = new[len(head): len(new) - len(tail)]
    return "," not in middle and "\n" not in middle and bool(strip(middle))


def para_edit_kind(p: Mapping[str, Any]) -> str:
    if p.get("kind") == "heading":
        return EDIT_LOCKED
    kind = p.get("edit")
    return kind if kind in EDIT_KINDS else EDIT_CLIENT


def detail_keys(doc: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for person in doc.get("people") or []:
        who = person.get("who") or person.get("role") or ""
        out[f"{person['key']}_name"] = f"{who} name"
        out[f"{person['key']}_dob"] = f"{who} date of birth"
    for fact in doc.get("facts") or []:
        out[fact["key"]] = fact.get("label", fact["key"])
    return out


def detail_values(doc: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for person in doc.get("people") or []:
        out[f"{person['key']}_name"] = person.get("name", "")
        out[f"{person['key']}_dob"] = person.get("dob", "")
    for fact in doc.get("facts") or []:
        out[fact["key"]] = fact.get("value", "")
    return out


def validate_submission(doc: Mapping[str, Any], body: Any) -> dict[str, Any]:
    if not isinstance(body, dict) or set(body) - BODY_KEYS:
        raise Refused("shape")
    typed = body.get("typed_name", "")
    typed_name = " ".join(_text(typed, NAME_MAX, "name").split())

    paras = doc.get("paras") or []
    changes: list[dict[str, Any]] = []
    needs_person = False
    raw = body.get("paragraphs", [])
    if not isinstance(raw, list) or len(raw) > MAX_PARAGRAPH_CHANGES:
        raise Refused("paragraphs")
    seen: set[int] = set()
    for item in raw:
        if not isinstance(item, dict) or set(item) - {"i", "para", "before", "after"}:
            raise Refused("paragraph_shape")
        i = item.get("i")
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(paras) or i in seen:
            raise Refused("paragraph_index")
        seen.add(i)
        p = paras[i]
        kind = para_edit_kind(p)
        if kind == EDIT_LOCKED:
            raise Refused("locked")
        old = p["text"]
        after = item.get("after")
        if after is not None:
            after = _text(after, PARAGRAPH_MAX, "paragraph_text")
        if p.get("lead"):
            if after is None or is_deleted(after):
                raise Refused("locked")
            if not lead_edit_allowed(doc, old, after):
                raise Refused("locked")
        elif after is not None and is_deleted(after):
            after = None
        if after == old or (after is None and is_deleted(old)):
            continue
        flag = kind == EDIT_STANDARD
        needs_person = needs_person or flag
        changes.append({"i": i, "para": p.get("n"), "edit": kind, "before": old, "after": after, "needs_person": flag})

    allowed = detail_keys(doc)
    values = detail_values(doc)
    details: list[dict[str, str]] = []
    raw = body.get("details", [])
    if not isinstance(raw, list) or len(raw) > MAX_DETAIL_CHANGES:
        raise Refused("details")
    seen_keys: set[str] = set()
    for item in raw:
        if not isinstance(item, dict) or set(item) - {"key", "field", "before", "after"}:
            raise Refused("detail_shape")
        key = item.get("key")
        if not isinstance(key, str) or key not in allowed or key in seen_keys:
            raise Refused("detail_key")
        seen_keys.add(key)
        after = _text(item.get("after"), DETAIL_MAX, "detail_text")
        if after != values.get(key, ""):
            details.append({"key": key, "label": allowed[key], "before": values.get(key, ""), "after": after})

    questions = {str(q.get("para")) for q in doc.get("questions") or []}
    answers: dict[str, str] = {}
    raw = body.get("answers", {})
    if not isinstance(raw, dict) or len(raw) > MAX_ANSWERS:
        raise Refused("answers")
    for key, value in raw.items():
        if key not in questions:
            raise Refused("answer_key")
        text = _text(value, ANSWER_MAX, "answer_text")
        if text.strip():
            answers[key] = text

    asked = sorted({q["para"] for q in doc.get("questions") or [] if isinstance(q.get("para"), int)})
    touched = {c["para"] for c in changes}
    unchanged = [n for n in asked if n not in touched and str(n) not in answers]
    return {"paragraphs": changes, "details": details, "answers": answers, "typed_name": typed_name, "needs_person": needs_person, "questions_asked": asked, "questions_unchanged": unchanged}
