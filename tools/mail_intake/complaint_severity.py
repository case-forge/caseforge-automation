#!/usr/bin/env python3
from __future__ import annotations

import html
import re

SOFT, HARD = "soft", "hard"
MAX_SOFT_CHARS = 600

_THING = (
    r"(?:order|orders|hearing(?:\s+date)?|court\s+date|paperwork|documents?|update|letter|bundle|draft|"
    r"response|reply|decision|outcome|case|matter|application|statement|form)"
)
CHASE_RE = re.compile(
    r"\bwhere\s+(?:is|are|'s)\s+(?:my|our|the|that)\s+" + _THING + r"\b"
    r"|\bwhere\s+(?:'s|s)\s+(?:my|our|the)\s+" + _THING + r"\b"
    r"|\bhow\s+long\s+(?:will|is|does|until|before|would|should|are)\b"
    r"|\bwhen\s+(?:will|can|should|do)\s+(?:i|we)\s+(?:hear|get|receive|expect|know|have)\b"
    r"|\bwhen\s+(?:will|is)\s+(?:the|my|our)\s+" + _THING + r"\s+(?:be\s+)?(?:ready|sent|come|coming|due|issued)\b"
    r"|\bany\s+(?:update|updates|news|progress)\b"
    r"|\b(?:just\s+)?(?:chasing|chasing\s+up|following\s+up|checking\s+in)\b"
    r"|\b(?:waiting|awaiting)\s+(?:for|on)\s+(?:an?\s+|the\s+|my\s+)?" + _THING + r"\b"
    r"|\bwhat(?:'s|\s+is)\s+(?:the\s+)?(?:status|progress|hearing\s+date)\b",
    re.IGNORECASE,
)

CRITICISM_RE = re.compile(
    r"unaccept|disgrac|appall|terrible|awful|useless|incompeten|negligen|shock|outrag|ridicul|insult"
    r"|unhappy|dissatisf|disappoint|not\s+happy|not\s+impressed|fed\s+up|frustrat|angry|furious|livid|upset|distress"
    r"|poor\s+service|bad\s+service|let\s+(?:me|us)\s+down|mislead|misled|\blie[sd]?\b|\blying\b|dishonest"
    r"|rude|unprofession|ignor|\bnever\b|\bno\s?one\b|\bnobody\b|not\s+heard|haven'?t\s+heard|hasn'?t\s+heard"
    r"|no\s+(?:reply|response|answer)|not\s+(?:replied|responded|answered|returned)|unanswered"
    r"|\bagain\b|\bseveral\b|\bmultiple\b|\brepeated|\bmany\s+times|\bcountless|\bevery\s+(?:day|week)"
    r"|\bweeks?\b|\bmonths?\b|\bages\b|\bforever\b|\btoo\s+long\b|\bso\s+long\b|\blong\s+time\b|\bdelay"
    r"|\bfees?\b|\bcosts?\b|\bbills?\b|\binvoice|\bcharg|\bpaid\b|\bpay\b|\bmoney\b|\brefund|overcharg"
    r"|barrister|\bcounsel\b|chambers|\bjudge\b|\bmagistrate|\bcafcass\b|\bsolicitor"
    r"|outcome|decision|\bresult\b|ruling|\bunfair|\bwrong\b|mistake|\berror\b|\bfault\b|blame"
    r"|complain|ombudsman|\bsra\b|regulat|report\s+(?:you|this)|\bsue\b|legal\s+action|compensat|negligen"
    r"|conduct|\bwhy\b|\bhow\s+dare|\bsack|\bsacked|sort\s+it|\bdemand|\burgent|\bimmediately|\basap\b|\bthreat",
    re.IGNORECASE,
)

_TAG_RE = re.compile(r"<[^>]+>")


def _plain(text: str) -> str:
    return " ".join(html.unescape(_TAG_RE.sub(" ", str(text or ""))).split())


def severity(subject: str, body: str, complaint_domain: str = "other") -> str:
    if str(complaint_domain or "").strip().lower() not in ("other", ""):
        return HARD
    text = _plain(body)
    heading = _plain(subject)
    if not text or len(text) > MAX_SOFT_CHARS:
        return HARD
    whole = f"{heading} {text}"
    if CRITICISM_RE.search(whole) or not CHASE_RE.search(whole):
        return HARD
    return SOFT
