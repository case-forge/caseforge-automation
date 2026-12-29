from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Hit:
    start: int
    end: int
    written: str
    suggestion: str
    why: str


def _alt(words: str) -> str:
    return "|".join(words.split())


_POSSESSED = _alt(
    "own car cars house home children child kids mother father dad mum mom family friends friend phone belongings "
    "property names name address parents daughter son sister brother partner things clothes bedroom room"
)
_BE_VERBS = _alt("is was were are has had will would could should")
_MODALS = _alt("will would could should can may might must shall did does do not never cannot")


def _rule(pattern: str, wrong: str, right: str, why: str) -> tuple[re.Pattern[str], str, str, str]:
    return re.compile(pattern, re.I), wrong, right, why


_RULES = (
    _rule(r"\b(?:(?:not|un)sure|know|knew|asked|ask|asking|wonder|wondered|wondering|decide|decided|unclear|check|checked|see|determine|determined|about)\s+(?P<w>weather)\b", "weather", "whether", "'weather' is the climate; 'whether' introduces a doubt"),
    _rule(r"\b(?P<w>weather)\s+or\s+not\b", "weather", "whether", "'weather or not' should be 'whether or not'"),
    _rule(r"\b(?:the|bad|good|hot|cold|wet|warm|nice|poor|terrible|lovely)\s+(?P<w>whether)\b", "whether", "weather", "'whether' introduces a doubt; 'weather' is the climate"),
    _rule(rf"\b(?P<w>there)\s+(?:{_POSSESSED})\b", "there", "their", "'there' is a place; 'their' belongs to them"),
    _rule(rf"\b(?P<w>they're)\s+(?:{_POSSESSED})\b", "they're", "their", "'they're' is 'they are'; 'their' belongs to them"),
    _rule(rf"\b(?P<w>their)\s+(?:{_BE_VERBS})\b", "their", "there", "'their' belongs to them; 'there' goes with 'is/was/were'"),
    _rule(r"\b(?P<w>their)\s+(?:going|being|always|never|really|very|too)\b", "their", "they're", "'their' belongs to them; 'they're' is 'they are'"),
    _rule(rf"\b(?:{_MODALS}|to|afraid\s+of|scared\s+of)\s+(?P<w>loose)\b(?!\s+(?:change|clothing|clothes|tooth|teeth|end|ends|fitting))", "loose", "lose", "'loose' is not tight; 'lose' is to be without"),
    _rule(r"\b(?P<w>loosing)\b", "loosing", "losing", "'loosing' is rare; 'losing' is the usual word"),
    _rule(r"\b(?:a|the|very|too|so|quite)\s+(?P<w>lose)\b", "lose", "loose", "'lose' is a verb; 'loose' is the adjective"),
    _rule(r"\b(?:the|an|a|no|any|adverse|negative|positive|emotional|significant|lasting|detrimental|big|great|huge|serious|bad|good|terrible|damaging|harmful|real)\s+(?P<w>affect)\b", "affect", "effect", "after 'the/an/a' the noun is 'effect'"),
    _rule(r"\b(?:will|would|could|may|might|can|did|does|not|badly|negatively|adversely|seriously)\s+(?P<w>effect)\s+(?:him|her|me|them|us|you|the|my|his|their|our|your)\b", "effect", "affect", "to influence is 'affect'"),
    _rule(r"\b(?:to|will|would|could|can|should|must|not|I|we|they|he|she)\s+(?P<w>practice)\b", "practice", "practise", "the verb is 'practise' in British English"),
    _rule(r"\b(?:the|a|my|his|her|their|good|medical|legal|common|current|standard|best)\s+(?P<w>practise)\b", "practise", "practice", "the noun is 'practice'"),
    _rule(r"\b(?:the|some|any|no|legal|my|his|her|their|your|good|bad|medical|professional|further|more|take|took|give|gave|given|seek|sought|get|got)\s+(?P<w>advise)\b", "advise", "advice", "the noun is 'advice'"),
    _rule(r"\b(?:to|will|would|could|should|can|they|she|he|I|we|you)\s+(?P<w>advice)\b", "advice", "advise", "the verb is 'advise'"),
    _rule(r"\b(?:asked|ask|asking|looking|looked|look|sought|seeking|seek|need|needs|needed|no|any)\s+for\s+(?P<w>supports)\b", "supports", "support", "'support' is not usually plural here"),
    _rule(r"\b(?:would|could|should|must|might|may)\s+(?P<w>of)\b", "of", "have", "'would of' is a mishearing of 'would have'"),
    _rule(r"\b(?:more|less|better|worse|rather|other|older|younger|bigger|smaller|greater|longer|later|earlier|higher|lower)\s+(?P<w>then)\b", "then", "than", "a comparison takes 'than'"),
    _rule(r"\b(?P<w>your)\s+(?:going|not|welcome|being|always|never)\b", "your", "you're", "'your' belongs to you; 'you're' is 'you are'"),
    _rule(r"\b(?P<w>you're)\s+(?:own|car|house|home|children|child|mother|father|phone|family|name|address)\b", "you're", "your", "'you're' is 'you are'; 'your' belongs to you"),
    _rule(r"\b(?P<w>who's)\s+(?:car|house|home|child|children|phone|mother|father|fault)\b", "who's", "whose", "'who's' is 'who is'; 'whose' belongs to someone"),
)


def _match_case(written: str, suggestion: str) -> str:
    return suggestion.capitalize() if written[:1].isupper() else suggestion


def hits(text: str) -> list[Hit]:
    found: list[Hit] = []
    for pattern, wrong, right, why in _RULES:
        for match in pattern.finditer(text):
            start, end = match.span("w")
            written = text[start:end]
            if written.lower().replace("’", "'") != wrong:
                continue
            found.append(Hit(start, end, written, _match_case(written, right), why))
    found.sort(key=lambda h: (h.start, h.end))
    out: list[Hit] = []
    for hit in found:
        if out and hit.start < out[-1].end:
            continue
        out.append(hit)
    return out
