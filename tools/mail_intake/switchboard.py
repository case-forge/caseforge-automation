#!/usr/bin/env python3
from __future__ import annotations

import re
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from mail_intake import complaint_severity

FAQ_PATH = Path(__file__).resolve().parent.parent.parent / "runtime-data" / "attendance-call-faq.md"

TOPICS = {
    "1": "Were our documents received",
    "2": "What happened at court / will the respondent attend",
    "3": "Which court",
    "4": "Is the order granted / sealed",
    "5": "Has the respondent been served",
    "6": "Next hearing date",
    "7": "Hearing link",
    "8": "What are we waiting for",
    "9": "General update",
    "0": "Has it been filed",
}

_I = re.IGNORECASE
_RESPONDENT = r"(?:respondent|he|she|they|him|her|the\s+other\s+side|my\s+ex|ex|father|mother|dad|mum|partner)"
_PATTERNS: dict[str, re.Pattern[str]] = {
    "1": re.compile(
        r"\b(?:did|have)\s+(?:you|u)\s+(?:get|got|receive[d]?)\s+(?:my|our|the)\s+(?:email|emails|document|documents|docs|statement|evidence|photos?|message|letter|forms?)\b"
        r"|\b(?:confirm|check)\s+(?:you(?:'ve|\s+have)\s+)?(?:got|receiv\w+)\s+(?:my|our)\b",
        _I,
    ),
    "2": re.compile(
        r"\bwhat\s+happened\s+(?:at|in)\s+(?:the\s+)?(?:court|hearing)\b"
        r"|\bhow\s+did\s+(?:the\s+)?(?:court|hearing)\s+go\b"
        r"|\b" + _RESPONDENT + r"\s+(?:be\s+)?(?:attend\w*|going\s+to\s+(?:be\s+)?(?:there|attend\w*)|(?:will|would)\s+be\s+(?:there|present|attending)|turn\w*\s+up|show\w*\s+up)\b"
        r"|\b(?:will|would|is|did|does)\s+(?:the\s+)?" + _RESPONDENT + r"\s+(?:be\s+)?(?:there|present|attend\w*|turn\w*\s+up|come|going\s+to\s+(?:be\s+)?(?:there|attend\w*))\b"
        r"|\bwill\s+(?:the\s+)?respondent\s+(?:be|attend)\b"
        r"|\bhas\s+(?:the\s+)?respondent\s+(?:attended|turned\s+up|come)\b"
        r"|\bdid\s+(?:the\s+)?(?:respondent|counsel|barrister)\s+attend\b",
        _I,
    ),
    "3": re.compile(
        r"\bwhich\s+court\s+(?:is|are|will|should|do)\b"
        r"|\bwhat\s+court\s+(?:is|are|will|should|do)\b"
        r"|\bwhich\s+court\s+(?:should\s+i|do\s+i)\s+(?:contact|call|ring|go)\b",
        _I,
    ),
    "4": re.compile(
        r"\b(?:has|have|is|was|been|when\s+will|when\s+is|any\s+news\s+(?:on|of|about))\b[^.?!\n]{0,30}\b(?:the\s+|my\s+|an\s+)?(?:court\s+)?orders?\b[^.?!\n]{0,30}\b(?:granted|sealed|made|approved|issued|ready|sent|come|coming|received|back)\b"
        r"|\b(?:waiting|awaiting)\s+(?:for\s+)?(?:on\s+)?(?:the\s+|my\s+)?(?:court\s+)?(?:sealed\s+)?orders?\b"
        r"|\bwhere\s+(?:is|'s)\s+(?:the\s+|my\s+)(?:sealed\s+)?(?:court\s+)?order\b"
        r"|\bwhen\s+(?:will|can)\s+(?:i|we)\s+(?:get|have|receive)\s+(?:the\s+|my\s+)(?:sealed\s+)?(?:court\s+)?order\b",
        _I,
    ),
    "5": re.compile(
        r"\b(?:has|have|had|was|been|is|will|when\s+will|when\s+is|when\s+did|did)\b[^.?!\n]{0,40}\b(?:served|service)\b"
        r"|\b" + _RESPONDENT + r"\b[^.?!\n]{0,20}\b(?:been\s+)?served\b"
        r"|\bproof\s+of\s+service\b",
        _I,
    ),
    "6": re.compile(
        r"\bwhen\s+(?:is|will\s+be|'s)\s+(?:the\s+|my\s+|our\s+)?(?:next\s+)?(?:court\s+)?(?:hearing|court\s+date|date)\b"
        r"|\b(?:next|first|final)\s+hearing\s+(?:date|time)\b"
        r"|\b(?:hearing|court)\s+(?:date|time)\s+(?:been\s+)?(?:set|fixed|confirmed|listed)\b"
        r"|\b(?:what|which)\s+(?:date|time|day)\s+(?:is|'s)\s+(?:the\s+|my\s+|our\s+)?(?:next\s+)?(?:hearing|court)\b"
        r"|\b(?:has|have|is|was)\s+(?:a\s+|the\s+)?(?:hearing|court)\s+(?:date|time)\b"
        r"|\b(?:what\s+)?time\s+(?:is|'s|do\s+i\s+need\s+to\s+be\s+at)\s+(?:the\s+|my\s+|our\s+)?(?:hearing|court)\b"
        r"|\bwhen\s+(?:is|'s)\s+(?:the\s+)?court\b",
        _I,
    ),
    "7": re.compile(
        r"\b(?:hearing|court|video|remote|teams|cvp|link)\b[^.?!\n]{0,30}\b(?:link|details|joining|join)\b"
        r"|\b(?:send|need|get|have)\b[^.?!\n]{0,15}\b(?:the\s+|a\s+)?(?:link|joining\s+details)\b[^.?!\n]{0,20}\b(?:hearing|court|remote)\b"
        r"|\bhow\s+do\s+i\s+join\b",
        _I,
    ),
    "8": re.compile(
        r"\bwhat\s+(?:are\s+we|is\s+happening|happens|is\s+the\s+next\s+step|'s\s+the\s+next\s+step|is\s+next|'s\s+next)\b[^.?!\n]{0,20}\b(?:waiting|next|now|step)\b"
        r"|\bwhat\s+(?:are\s+we|are\s+you)\s+waiting\s+(?:for|on)\b"
        r"|\bwhat(?:'s|\s+is)\s+(?:the\s+)?next\s+step\b"
        r"|\bdo\s+i\s+need\s+to\s+do\s+anything(?:\s+(?:now|else|more))?\b"
        r"|\bwhat\s+(?:do|should)\s+i\s+do\s+(?:now|next)\b"
        r"|\bwhat\s+happens\s+next\b",
        _I,
    ),
    "9": re.compile(
        r"\bany\s+(?:update|updates|news|progress)\b"
        r"|\b(?:an?\s+)?update\s+(?:please|on\s+(?:my|the|our)\s+(?:case|matter|application))\b"
        r"|\b(?:just\s+)?(?:chasing(?:\s+up)?|following\s+up|checking\s+in)\b"
        r"|\bwhat(?:'s|\s+is)\s+(?:the\s+)?(?:status|progress)\b"
        r"|\bhow\s+(?:is|'s)\s+(?:my|the|our)\s+(?:case|matter|application)\s+(?:going|progressing)\b"
        r"|\bwhen\s+(?:will|can)\s+(?:i|we)\s+(?:hear|know)\b",
        _I,
    ),
    "0": re.compile(
        r"\b(?:has|have|had|was|were|been)\b[^.?!\n]{0,40}\b(?:filed|submitted|sent\s+to\s+(?:the\s+)?court|lodged|gone\s+to\s+(?:the\s+)?court)\b"
        r"|\b(?:application|papers|documents|forms?|c100|fl401|statement)\b[^.?!\n]{0,40}\b(?:been\s+)?(?:filed|submitted|sent\s+to\s+(?:the\s+)?court|lodged)\b",
        _I,
    ),
}

HARDER_RE = re.compile(
    r"\bsio\b|special\s+measure|screen|intermediar|ground\s+rules|interpreter|vulnerab|safeguard|safety|safe\b"
    r"|danger|scared|afraid|frightened|threat|assault|abus|violen|police|\bharm|self[-\s]?harm|suicid|child(?:ren)?\s+(?:is|are|was|were)\s+(?:being|at\s+risk)"
    r"|\bapply\b|\bapplication\s+for\b|\bnew\s+(?:order|application)\b|\bvary\b|\bvariation\b|\benforce|\bbreach|\bcontempt"
    r"|\badvice\b|\badvise\b|\bshould\s+i\b|\bcan\s+i\b|\bcould\s+i\b|\bam\s+i\s+able\b|\bwould\s+it\s+be\s+possible\b"
    r"|\blegal\s+aid\b|\bevidence\s+of\b|\bwitness\b|\bposition\s+statement\b",
    re.IGNORECASE,
)

MAX_QUESTIONS = 3


def _plain(text: str) -> str:
    return complaint_severity._plain(text)


def codes(subject: str, body: str, complaint_domain: str = "other") -> list[str]:
    if str(complaint_domain or "").strip().lower() not in ("other", "none", ""):
        return []
    text = _plain(body)
    heading = _plain(subject)
    if not text or len(text) > complaint_severity.MAX_SOFT_CHARS:
        return []
    whole = f"{heading} {text}"
    if complaint_severity.CRITICISM_RE.search(whole) or HARDER_RE.search(whole):
        return []
    if text.count("?") > MAX_QUESTIONS:
        return []
    found = [code for code in "1234567890" if _PATTERNS[code].search(whole)]
    if len(found) > 1 and "9" in found:
        found.remove("9")
    return found


def topic(found: list[str]) -> str:
    return "; ".join(TOPICS[c] for c in found if c in TOPICS)


def labels() -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        text = FAQ_PATH.read_text(encoding="utf-8")
    except OSError:
        return out
    inside = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            inside = line.startswith("## Client Switchboard")
            continue
        if not inside or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) >= 2 and re.fullmatch(r"\d", cells[0]):
            out[cells[0]] = cells[1]
    return out


def backfill(*, apply: bool = False) -> list[dict[str, str]]:
    from vergil import attention_store

    rows: list[dict[str, str]] = []
    for item in attention_store.list_open(kinds=("complaint",), limit=2000):
        if item.get("severity") != "soft":
            continue
        found = codes(str(item.get("subject") or ""), str(item.get("summary") or ""), str(item.get("complaint_domain") or "other"))
        if not found:
            continue
        done = False
        if apply:
            done = attention_store.relabel(item["item_id"], "switchboard", "SWITCHBOARD", topic(found))
        rows.append({
            "item_id": str(item["item_id"]), "matter_id": str(item.get("matter_id") or ""),
            "codes": ",".join(found), "action": "moved" if done else ("would move" if not apply else "unchanged"),
        })
    return rows


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Move open soft complaints that are routine questions to switchboard.")
    parser.add_argument("--apply", action="store_true", help="make the change (default: list only)")
    args = parser.parse_args()
    print(json.dumps(backfill(apply=args.apply), indent=2))
