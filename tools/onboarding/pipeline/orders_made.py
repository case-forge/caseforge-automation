from __future__ import annotations

import re
from collections.abc import Iterable

COURT_ORDER = "court's order"
COURT_NOTICE = "court's notice of hearing"

_ON_PAPER = re.compile(r"\bon\s+the\s+papers\b|\bmade\s+upon\s+issue\b|\border\s+without\s+a\s+hearing\b|\bupon\s+(?:the\s+court\s+)?(?:having\s+)?(?:read|reading|consider|considering)\b", re.I)
_ATTENDED = re.compile(r"\bupon\s+hearing\b|\bhaving\s+heard\b|\bin\s+attendance\b|\bsitting\b[^.]{0,80}\bhearing\b|\bat\s+a\s+(?:with(?:out)?|on)[\s-]+notice\s+hearing\b", re.I)
_MINDED_TO_REFUSE = re.compile(r"\bminded\s+to\s+(?:refuse|decline)\b|\bgrounds\s+for\s+making\s+a\s+without\s+notice\s+order\s+(?:appear\s+not\s+to\s+be|are\s+not)\b", re.I)
_DECLINED = re.compile(
    r"\bnot\s+just\s+and\s+convenient\s+to\s+do\s+so\b|\bcriteria\s+for\s+an?\s+(?:ex[\s-]+parte|without\s+notice)\s+order\b[^.]{0,80}\bnot\s+met\b"
    r"|\brefused\s+the\s+application\s+for\s+an?\s+(?:urgent\s+)?(?:ex[\s-]+parte|without\s+notice)\b", re.I)
_DEADLINE = re.compile(r"\boral\s+hearing\b[^.]{0,200}?\bwithin\s+(\d{1,3})\s+(hours?|days?)\b", re.I)


def _flat(text: str) -> str:
    return " ".join(str(text or "").split())


def made(text: str) -> list[str]:
    import order_codes

    return order_codes.codes_made_in(text)


def minded_to_refuse(text: str) -> bool:
    flat = _flat(text)
    return bool(_MINDED_TO_REFUSE.search(flat)) and not made(flat)


def declined(text: str) -> bool:
    flat = _flat(text)
    return bool(_DECLINED.search(flat) or _MINDED_TO_REFUSE.search(flat)) and not made(flat)


def deadline(text: str) -> str:
    found = _DEADLINE.search(_flat(text))
    return f"{found.group(1)} {found.group(2).lower()}" if found else ""


def on_paper(text: str) -> bool:
    flat = _flat(text)
    return bool(_ON_PAPER.search(flat)) and not _ATTENDED.search(flat)


def phrase(order_texts: Iterable[str], codes: Iterable[str]) -> str:
    from onboarding.pipeline import court_common as cc

    texts = list(order_texts)
    if not texts:
        return COURT_NOTICE
    wanted = list(codes)
    found = {code for text in texts for code in made(text)}
    names = [c for c in wanted if c in found]
    return cc.order_phrase(names) if names else COURT_ORDER
