#!/usr/bin/env python3
from __future__ import annotations

import copy
import re
import zipfile
from pathlib import Path
from typing import Any, Iterable, Mapping

from docx import Document
from docx.oxml.ns import qn
from docx.shared import RGBColor
from docx.text.run import Run
from documents import doc_properties

RED = "FF0000"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

SLOT_FACTS: dict[str, str] = {
    "case number": "case_number",
    "court name": "court_place",
    "applicant name": "applicant_name",
    "respondent name": "respondent_name",
    "respondent’s name": "respondent_name",
    "respondent's name": "respondent_name",
    "respondent address": "respondent_address",
    "respondent dob": "respondent_dob",
    "name of judge": "judge_name",
    "date": "order_date",
    "time and date": "hearing_time_and_date",
    "date and time": "hearing_time_and_date",
    "time": "hearing_time",
    "type of hearing": "hearing_type",
    "name of child": "single_child_name",
    "applicant firm name": "firm_name",
    "name of police force": "police_force_name",
}
PLURAL_CHILD = "ren"
PRONOUNS = frozenset({"he", "she", "him", "her", "his", "hers", "their", "they", "them", "himself", "herself", "themselves"})
NEEDS_A_PERSON = {
    "name": "a name whose owner depends on the sentence (a party, the advocate, a person ordered)",
    "applicant": "a role word or a name: depends on the sentence",
    "respondent": "a role word or a name: depends on the sentence",
    "the applicant": "a role word or a name: depends on the sentence",
    "the respondent": "a role word or a name: depends on the sentence",
    "applicant’s": "a role word or a name: depends on the sentence",
    "respondent’s": "a role word or a name: depends on the sentence",
    "insert": "an instruction to insert wording",
    "set out": "an instruction to set out wording",
    "state": "an instruction to state something",
    "specify": "an instruction to specify something",
    "amount": "a sum no fact on the file gives",
    "number": "a number no fact on the file gives",
    "para number": "a paragraph number that depends on the order's own numbering",
    "etc": "an instruction",
    "s": "a plural ending that depends on the sentence",
}

CONDITIONALS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("without_notice", (r"\(in the case of an order made without notice\)", r"\(where the order was made without notice\)"), "without_notice"),
    ("short_notice", (r"\(in the case of an order made following the giving of short informal notice\)",), "short_notice"),
)

def _title(words: str) -> str:
    return " ".join(w if w in ("of", "the") else w.capitalize() for w in words.split())


def _police_head(facts: Mapping[str, Any], m: re.Match) -> str | None:
    force = str(facts.get("police_force_name") or "").strip()
    if not force:
        return None
    if re.search(r"metropolitan", force, re.IGNORECASE):
        return _title("commissioner of the metropolitan police")
    return f"{_title('chief constable')} of {force}"


def _notice(facts: Mapping[str, Any], m: re.Match) -> str | None:
    if facts.get("without_notice") is True:
        return "without notice"
    if facts.get("short_notice") is True:
        return "on short informal notice"
    return None


def _application(facts: Mapping[str, Any], m: re.Match) -> str | None:
    if facts.get("application_orally") is True:
        return "orally at this hearing"
    c2_date = str(facts.get("c2_date") or "").strip()
    return f"on Form C2 dated {c2_date}" if c2_date else None


def _by_consent(facts: Mapping[str, Any], m: re.Match) -> str | None:
    consent = facts.get("by_consent")
    if consent is True:
        return m.group(1) + m.group(2)
    return "" if consent is False else None


CHOICES: tuple[tuple[str, re.Pattern, Any], ...] = (
    ("police_head", re.compile(r"\[commissioner of the metropolitan police\]\s*/\s*\[chief constable of \[name of police force\]\]", re.IGNORECASE), _police_head),
    ("notice", re.compile(r"\[without notice\]\s*/\s*\[on short informal notice\]", re.IGNORECASE), _notice),
    ("application", re.compile(r"\[on Form C2 dated \[date\]\]\s*/\s*\[orally at this hearing\]", re.IGNORECASE), _application),
    ("by_consent", re.compile(r"(\s?)\[(BY CONSENT)\]", re.IGNORECASE), _by_consent),
)

_GROUP_RE = re.compile(r"[\[\]]")
_PAREN_INSTRUCTION_RE = re.compile(
    r"\((?:in the case|where|if|only|delete|include|use|optional|insert)[^()]{3,120}\)", re.IGNORECASE
)




def _own_runs(p) -> list:
    runs = []
    for r in p.iter(qn("w:r")):
        node, own, deleted = r.getparent(), True, False
        while node is not None and node is not p:
            if node.tag == qn("w:p"):
                own = False
                break
            if node.tag == qn("w:del"):
                deleted = True
            node = node.getparent()
        if own and not deleted and node is p:
            runs.append(r)
    return runs


def _run_text(r) -> str:
    return "".join(t.text or "" for t in r.findall(qn("w:t")))


def _splittable(r) -> bool:
    return all(child.tag in (qn("w:rPr"), qn("w:t")) for child in r)


def _set_run_text(r, text: str) -> None:
    ts = r.findall(qn("w:t"))
    if not ts:
        t = r.makeelement(qn("w:t"), {})
        r.append(t)
        ts = [t]
    ts[0].text = text
    ts[0].set(XML_SPACE, "preserve")
    for extra in ts[1:]:
        r.remove(extra)


def paragraph_text(p) -> str:
    return "".join(_run_text(r) for r in _own_runs(p))


def _groups(text: str) -> list[dict[str, Any]]:
    stack: list[int] = []
    found: list[dict[str, Any]] = []
    for m in _GROUP_RE.finditer(text):
        if m.group() == "[":
            stack.append(m.start())
        elif stack:
            start = stack.pop()
            found.append({"start": start, "end": m.end(), "leaf": True, "text": text[start + 1 : m.end() - 1]})
    for outer in found:
        outer["leaf"] = not any(o is not outer and outer["start"] < o["start"] and o["end"] < outer["end"] for o in found)
    return sorted(found, key=lambda g: g["start"])


def normalise_slot(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().strip(".,;:")).lower()




def _explode(r) -> None:
    content = [c for c in r if c.tag != qn("w:rPr")]
    if len(content) <= 1:
        return
    rpr = r.find(qn("w:rPr"))
    previous = r
    for child in content[1:]:
        r.remove(child)
        piece = r.makeelement(qn("w:r"), {})
        if rpr is not None:
            piece.append(copy.deepcopy(rpr))
        piece.append(child)
        previous.addnext(piece)
        previous = piece


def _isolate(p, start: int, end: int) -> list:
    for boundary in (start, end):
        pos = 0
        for r in _own_runs(p):
            text = _run_text(r)
            if pos < boundary < pos + len(text):
                if not _splittable(r):
                    _explode(r)
                    return _isolate(p, start, end)
                right = copy.deepcopy(r)
                _set_run_text(r, text[: boundary - pos])
                _set_run_text(right, text[boundary - pos :])
                r.addnext(right)
                break
            pos += len(text)
    covered, pos = [], 0
    for r in _own_runs(p):
        text = _run_text(r)
        if text and pos >= start and pos + len(text) <= end:
            covered.append(r)
        pos += len(text)
    return covered


def _is_red(r) -> bool:
    color = r.find(qn("w:rPr") + "/" + qn("w:color"))
    return color is not None and (color.get(qn("w:val")) or "").upper() == RED


def _paint(r, red: bool) -> None:
    run = Run(r, None)
    run.font.color.rgb = RGBColor(0xFF, 0x00, 0x00) if red else None


def _replace_span(p, start: int, end: int, value: str) -> bool:
    runs = _isolate(p, start, end)
    if not runs:
        return False
    first = runs[0]
    for r in runs[1:]:
        if _splittable(r):
            r.getparent().remove(r)
        else:
            _set_run_text(r, "")
    _set_run_text(first, value)
    if _is_red(first):
        _paint(first, False)
    return True


def _overlaps_red(p, start: int, end: int) -> bool:
    pos = 0
    for r in _own_runs(p):
        text = _run_text(r)
        if text and pos < end and pos + len(text) > start and _is_red(r):
            return True
        pos += len(text)
    return False


def is_slot(p, group: dict[str, Any]) -> bool:
    key = normalise_slot(group["text"])
    known = key in SLOT_FACTS or key in PRONOUNS or key in NEEDS_A_PERSON or key == PLURAL_CHILD
    return known or _overlaps_red(p, group["start"], group["end"])


def _mark_red(p, start: int, end: int) -> None:
    for r in _isolate(p, start, end):
        if not _is_red(r):
            _paint(r, True)




def classify(slot: str, facts: Mapping[str, Any]) -> tuple[str, str]:
    key = normalise_slot(slot)
    if key == PLURAL_CHILD:
        children = facts.get("child_names")
        if isinstance(children, (list, tuple)) and children:
            return "fill", (PLURAL_CHILD if len(children) > 1 else "")
        return "no fact", "the number of children is not known"
    if key in PRONOUNS:
        return "pronoun", "a pronoun: parties are named, never guessed at"
    fact = SLOT_FACTS.get(key)
    if fact:
        value = _fact(fact, facts)
        if value:
            return "fill", value
        return "no fact", f"no {fact.replace('_', ' ')} on the file"
    if key in NEEDS_A_PERSON:
        return "person", NEEDS_A_PERSON[key]
    return "unknown", "a slot the filler has no rule for"


def _fact(name: str, facts: Mapping[str, Any]) -> str:
    if name == "single_child_name":
        children = facts.get("child_names")
        return str(children[0]).strip() if isinstance(children, (list, tuple)) and len(children) == 1 else ""
    return str(facts.get(name) or "").strip()




def _paragraphs(doc) -> Iterable[Any]:
    yield from doc.element.body.iter(qn("w:p"))
    for section in doc.sections:
        for part in (section.header, section.footer, section.first_page_header, section.first_page_footer):
            if part is not None and not part.is_linked_to_previous:
                yield from part._element.iter(qn("w:p"))


def _settle_conditionals(doc, facts: Mapping[str, Any], report: dict[str, Any]) -> None:
    for p in list(_paragraphs(doc)):
        text = paragraph_text(p)
        for cid, patterns, fact in CONDITIONALS:
            for pattern in patterns:
                m = re.search(pattern, text, re.IGNORECASE)
                if not m:
                    continue
                known = facts.get(fact)
                if known is True:
                    tail = 1 if text[m.end() : m.end() + 1] == " " else 0
                    if _replace_span(p, m.start(), m.end() + tail, ""):
                        report["conditionals"].append({"id": cid, "result": "unwrapped", "text": m.group()})
                elif known is False and p.getparent() is not None and p.getparent().tag == qn("w:body") and m.start() == 0:
                    p.getparent().remove(p)
                    report["conditionals"].append({"id": cid, "result": "paragraph removed", "text": m.group()})
                else:
                    report["instructions"].append({"text": m.group(), "why": f"the fact {fact} is not known"})
                break
            else:
                continue
            break


def _settle_choices(doc, facts: Mapping[str, Any], report: dict[str, Any]) -> None:
    for p in list(_paragraphs(doc)):
        for cid, pattern, resolver in CHOICES:
            for m in reversed(list(pattern.finditer(paragraph_text(p)))):
                value = resolver(facts, m)
                if value is not None and _replace_span(p, m.start(), m.end(), value):
                    report["choices"].append({"id": cid, "result": value.strip() or "removed"})


def _list_other_instructions(doc, report: dict[str, Any]) -> None:
    listed = {i["text"] for i in report["instructions"]}
    for p in _paragraphs(doc):
        for m in _PAREN_INSTRUCTION_RE.finditer(paragraph_text(p)):
            if m.group() not in listed:
                report["instructions"].append({"text": m.group(), "why": "an instruction no fact settles"})
                listed.add(m.group())


def fill_paragraph(p, facts: Mapping[str, Any], report: dict[str, Any]) -> None:
    text = paragraph_text(p)
    if "[" not in text:
        return
    for group in reversed([g for g in _groups(text) if g["leaf"] and is_slot(p, g)]):
        kind, value = classify(group["text"], facts)
        if kind == "fill" and _replace_span(p, group["start"], group["end"], value):
            report["filled"].append({"slot": normalise_slot(group["text"]), "value": value})
    text = paragraph_text(p)
    groups = _groups(text)
    for group in groups:
        if not is_slot(p, group) and group["leaf"]:
            report["stock_brackets"].append(text[group["start"] : group["end"]])
            continue
        if not group["leaf"]:
            kind, why = "composite", "a slot that holds other slots or wording"
        else:
            kind, why = classify(group["text"], facts)[0:2]
            if kind == "fill":
                kind, why = "structure", "the slot sits in a run that holds more than text"
            after = text[group["end"] : group["end"] + 5]
            before = text[max(0, group["start"] - 5) : group["start"]]
            if re.match(r"\s*/\s*\[", after) or re.search(r"\]\s*/\s*$", before):
                kind, why = "alternative", "one of two alternatives: a person chooses"
        report["unresolved"].append({"slot": normalise_slot(group["text"]), "kind": kind, "why": why})
        if group["leaf"]:
            _mark_red(p, group["start"], group["end"])
    for group in groups:
        if not group["leaf"]:
            _mark_red(p, group["start"], group["start"] + 1)
            _mark_red(p, group["end"] - 1, group["end"])


def fill_document(source: Path | str, output: Path | str, facts: Mapping[str, Any]) -> dict[str, Any]:
    doc = Document(str(source))
    report: dict[str, Any] = {"filled": [], "unresolved": [], "conditionals": [], "choices": [], "instructions": [], "stock_brackets": []}
    _settle_conditionals(doc, facts, report)
    _settle_choices(doc, facts, report)
    for p in list(_paragraphs(doc)):
        fill_paragraph(p, facts, report)
    _list_other_instructions(doc, report)
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    doc_properties.stamp(doc)
    doc.save(str(output))
    report["output"] = str(output)
    return report


def slots_of(source: Path | str) -> dict[str, Any]:
    doc = Document(str(source))
    slots: dict[str, int] = {}
    instructions: dict[str, int] = {}
    for p in _paragraphs(doc):
        text = paragraph_text(p)
        for group in _groups(text):
            if group["leaf"]:
                key = normalise_slot(group["text"])
                slots[key] = slots.get(key, 0) + 1
        for m in _PAREN_INSTRUCTION_RE.finditer(text):
            instructions[m.group().lower()] = instructions.get(m.group().lower(), 0) + 1
    return {"slots": dict(sorted(slots.items())), "instructions": dict(sorted(instructions.items()))}


def is_docx(path: Path) -> bool:
    try:
        return path.suffix.lower() == ".docx" and zipfile.is_zipfile(path)
    except OSError:
        return False
