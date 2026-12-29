from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable, Sequence

import firm_pack

ORDER_SEQUENCE = ("NMO", "OO", "CAO", "PSO", "SIO")
ORDER_NAMES = {
    "NMO": "Non-Molestation Order",
    "OO": "Occupation Order",
    "CAO": "Child Arrangements Order",
    "PSO": "Prohibited Steps Order",
    "SIO": "Specific Issue Order",
}
_ORDER_ALT = r"(?:non[\s-]*molestation|occupation|child(?:ren)?\s+arrangements?|prohibited\s+steps?|specific\s+issues?)"
_ORDER_UNIT = rf"(?:an?\s+)?{_ORDER_ALT}\s+orders?"
_ORDERS_RE = re.compile(rf"{_ORDER_UNIT}(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+){_ORDER_UNIT})*", re.I)
_KID = r"(?:children|child|kids|sons?|daughters?)"
_KID_PHRASE = rf"(?:my|our|the|their)\s+{_KID}(?:['’]s|s['’])?"
_KIDS_ME_RE = re.compile(rf"(?:myself|me|i|we|us)\s+and\s+{_KID_PHRASE}|{_KID_PHRASE}\s+and\s+(?:i|me|myself|us)\b", re.I)
_KIDS_RE = re.compile(_KID_PHRASE, re.I)


def codes_of(value: object) -> list[str]:
    items = value if isinstance(value, (list, tuple, set, frozenset)) else str(value or "").split(",")
    wanted = {str(c).strip().upper() for c in items if str(c).strip()}
    return [c for c in ORDER_SEQUENCE if c in wanted]



def orders_phrase(codes: Iterable[str], *, article: bool = True) -> str:
    names = [ORDER_NAMES[c] for c in codes if c in ORDER_NAMES]
    if not names:
        return ""
    text = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    if not article:
        return text
    return ("an " if text[:1].upper() in "AEIOU" else "a ") + text



def codes_in_phrase(text: str) -> list[str]:
    low = str(text or "").lower().replace("non molestation", "non-molestation")
    found = [c for c, name in ORDER_NAMES.items() if name.lower() in low or (c == "CAO" and "child arrangements" in low)]
    if re.search(r"prohibited\s+steps?\b", low) and "PSO" not in found:
        found.append("PSO")
    return [c for c in ORDER_SEQUENCE if c in found]

_NUMBER_WORDS = {"one": 1, "a": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}


def children_kind(texts: Iterable[str], record_matters: str = "") -> str:
    for text in texts:
        m = re.search(r"\bI have\s+(?P<n>\d+|one|two|three|four|five|six|seven|eight|a)\s+(?:\w+\s+)?child(?:ren)?\b(?P<rest>[^.]*)", text, re.I)
        if m and not re.search(r"previous relationship|another relationship|different relationship", m.group("rest"), re.I):
            n = m.group("n").lower()
            count = int(n) if n.isdigit() else _NUMBER_WORDS.get(n, 0)
            if count:
                return "one" if count == 1 else "many"
    if re.search(r"\(\s*A\s+MINOR\s*\)", record_matters or "", re.I):
        return "one"
    if re.search(r"\(\s*MINORS\s*\)", record_matters or "", re.I):
        return "many"
    return ""



def _kind_of_text(text: str) -> str:
    if re.search(r"\b(?:children|sons|daughters|kids)\b", text, re.I):
        return "many"
    if re.search(r"\b(?:child|son|daughter)\b", text, re.I):
        return "one"
    return ""


@dataclass(frozen=True)
class Block:
    id: str
    template: str
    match: re.Pattern
    kind: str = "paragraph"
    orders: frozenset = frozenset()
    slots: tuple = ()


@dataclass
class Applied:
    text: str
    block: str = ""
    changed: bool = False


@lru_cache(maxsize=1)
def _wording() -> dict:
    return firm_pack.profile_json("statement-wording")


def _load() -> tuple[Block, ...]:
    blocks = []
    for entry in _wording()["passages"]:
        pattern = re.compile(entry["match"], re.I | re.S)
        slots = tuple(pattern.groupindex) + (("orders",) if "{orders}" in entry["text"] else ())
        blocks.append(Block(entry["id"], entry["text"], pattern, entry.get("kind", "paragraph"), frozenset(entry.get("orders", ())), slots))
    return tuple(blocks)


CATALOGUE = _load()
BLOCKS = {block.id: block for block in CATALOGUE}


def _write(block: Block, text: str, codes: Sequence[str]) -> str | None:
    found = block.match.fullmatch(text.strip())
    if not found or (block.orders and not block.orders & set(codes)):
        return None
    if block.kind == "end":
        return text
    return block.template.format(**{"orders": orders_phrase(codes), **{k: v or "" for k, v in found.groupdict().items()}})


def apply_blocks(texts: Sequence[str], codes: Sequence[str], children: str = "") -> list[Applied]:
    codes = codes_of(list(codes))
    out = []
    for text in texts:
        result = Applied(text)
        if codes and text and text.strip():
            for block in CATALOGUE:
                new = _write(block, text, codes)
                if new is not None:
                    result = Applied(new, block.id, new != text)
                    break
        out.append(result)
    return out


def stock_only(texts: Sequence[str], codes: Sequence[str], children: str = "") -> list[bool]:
    stock = {b.id for b in CATALOGUE if b.kind != "end" and not b.match.groupindex}
    return [a.block in stock for a in apply_blocks(texts, codes, children)]


def identify(text: str) -> str:
    codes = codes_in_phrase(text or "") or list(ORDER_SEQUENCE)
    return next((b.id for b in CATALOGUE if text and _write(b, text, codes) is not None), "")


def orders_asked(text: str) -> list[str]:
    found = re.search(_wording()["orders_asked"], text or "", re.I | re.S)
    return codes_in_phrase(found.group("orders")) if found else []


def respondent_named(text: str) -> str:
    found = re.search(_wording()["respondent_named"], text or "", re.S)
    return found.group("name").strip() if found else ""
