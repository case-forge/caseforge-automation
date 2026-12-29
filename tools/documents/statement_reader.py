from __future__ import annotations

import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from docx import Document
from docx.oxml.ns import qn
from docx.text.run import Run

import atomic_json
from documents.statement_proofread import isolate, statement_paragraphs

AUTHOR = "Statement reader"
FACT_TYPES = ("child", "relationship_start", "relationship_end", "marriage_date", "divorce_date", "relationship_kind", "orders_asked", "respondent", "address_withheld")

PROMPT = """You are reading a UK family-law witness statement written by a client. Extract facts, copying only what the
statement says. Never infer, calculate or complete anything: if a fact is not stated, leave it out.

Each paragraph starts with its number in square brackets. Reply with JSON only: a list of objects
{{"type": <one of {types}>, "value": "<the fact as written in the statement>", "rel": "<for a child only: the relationship to the client if stated, else empty>",
"evidence": "<an exact quote copied from the paragraph, as short as will do, that contains the value>", "paragraph": <number>}}.

Types: child (the child's name as written); relationship_start and relationship_end (as written, for example a year, or a month and year;
only when the statement gives one); marriage_date and divorce_date (the date the parties married, or the divorce or dissolution was granted, as written; only when stated); relationship_kind (married, intimate relationship, former partners and so on, in the client's own words);
orders_asked (the orders named in the paragraph beginning "I make this statement in support of my application for"); respondent (the respondent's
name as written); address_withheld (value "true", only when the statement says the client's address is withheld or confidential).

{body}
"""

_APOS = "'‘’ʼ`"
_DASH = "-‐‑‒–—−"
_WITHHELD_RE = re.compile(r"(?i)address.{0,80}(withh|not (?:be )?disclos|confidential|c8)|(withh|not (?:be )?disclos|confidential|c8).{0,80}address")


@dataclass
class Fact:
    type: str
    value: str
    evidence: str
    para: int
    rel: str = ""


def _norm(text: str) -> str:
    out = re.sub(rf"[{re.escape(_APOS)}]", "'", str(text or ""))
    out = re.sub(rf"[{re.escape(_DASH)}]", "-", out)
    return re.sub(r"\s+", " ", out).strip().lower()


def _flex_regex(span: str) -> re.Pattern[str] | None:
    tokens = str(span or "").split()
    if not tokens:
        return None
    parts = []
    for tok in tokens:
        piece = ""
        for ch in tok:
            if ch in _APOS:
                piece += f"[{re.escape(_APOS)}]"
            elif ch in _DASH:
                piece += f"[{re.escape(_DASH)}]"
            else:
                piece += re.escape(ch)
        parts.append(piece)
    return re.compile(r"\s+".join(parts))


def locate(text: str, span: str) -> tuple[int, int] | None:
    rx = _flex_regex(span)
    m = rx.search(text) if rx else None
    return (m.start(), m.end()) if m else None


def numbered_body(paras: Sequence[tuple[int, str]]) -> str:
    return "\n".join(f"[{n}] {' '.join(text.split())}" for n, (_i, text) in enumerate(paras))


def _parse_json_list(text: str) -> list[dict[str, Any]]:
    m = re.search(r"\[.*\]", text or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else []
    except ValueError:
        return []
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []




def extract(paras: Sequence[tuple[int, str]], runner: Callable[[str], tuple[str, dict[str, Any]]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    prompt = PROMPT.format(types=", ".join(FACT_TYPES), body=numbered_body(paras))
    text, meta = runner(prompt)
    return _parse_json_list(text), dict(meta or {})




def verify(claims: Sequence[dict[str, Any]], paras: Sequence[tuple[int, str]]) -> tuple[list[Fact], dict[str, int]]:
    drops: dict[str, int] = {}

    def drop(why: str) -> None:
        drops[why] = drops.get(why, 0) + 1

    facts: list[Fact] = []
    seen: set[tuple[str, str]] = set()
    for c in claims:
        ftype = str(c.get("type") or "").strip()
        value = " ".join(str(c.get("value") or "").split())
        evidence = " ".join(str(c.get("evidence") or "").split())
        rel = " ".join(str(c.get("rel") or "").split())
        try:
            para = int(c.get("paragraph"))
        except (TypeError, ValueError):
            drop("bad_paragraph")
            continue
        if ftype not in FACT_TYPES:
            drop("unknown_type")
            continue
        if not 0 <= para < len(paras):
            drop("bad_paragraph")
            continue
        if not evidence or locate(paras[para][1], evidence) is None:
            drop("evidence_not_in_paragraph")
            continue
        if ftype == "address_withheld":
            if not _WITHHELD_RE.search(evidence):
                drop("value_not_in_evidence")
                continue
            value = "true"
        elif not value or _norm(value) not in _norm(evidence):
            drop("value_not_in_evidence")
            continue
        if ftype == "child" and rel and _norm(rel) not in _norm(evidence):
            rel = ""
        if ftype != "child":
            rel = ""
        key = (ftype, _norm(value))
        if key in seen:
            drop("duplicate")
            continue
        seen.add(key)
        facts.append(Fact(ftype, value, evidence, para, rel))
    return facts, drops




def _clean(s: str) -> str:
    return " ".join(str(s).replace("|", "/").split())


def comment_text(f: Fact) -> str:
    if f.type == "child":
        return f"[fact:child] name={_clean(f.value)} | rel={_clean(f.rel)}"
    return f"[fact:{f.type}] value={_clean(f.value)}"


def write_comments(source: Path, output: Path, facts: Sequence[Fact], paras: Sequence[tuple[int, str]]) -> dict[str, Any]:
    if Path(source).resolve() == Path(output).resolve():
        raise ValueError("the output must be a different file: the original is never modified")
    doc = Document(str(source))
    if not hasattr(doc, "add_comment"):
        raise RuntimeError("python-docx 1.2 or later is needed for comments")
    written = 0
    located = []
    for f in facts:
        span = locate(paras[f.para][1], f.evidence)
        if span:
            located.append((f, span))
    for f, (start, end) in sorted(located, key=lambda t: (t[0].para, -t[1][0])):
        paragraph = doc.paragraphs[paras[f.para][0]]
        inside, _ = isolate(paragraph._p, start, end)
        if inside:
            doc.add_comment(runs=[Run(r, paragraph) for r in inside], text=comment_text(f), author=AUTHOR, initials="VR")
            written += 1
    doc.save(str(output))
    atomic_json.atomic_write_json(Path(output).with_suffix(".facts.json"), [asdict(f) for f in facts])
    return {"comments": written, "facts": len(facts)}



_COMMENT_RE = re.compile(r"^\[fact:(?P<type>[a-z_]+)\]\s*(?P<body>.*)$", re.S)


def _anchored_text(doc, comment_id: str) -> tuple[str, int | None]:
    for i, p in enumerate(doc.paragraphs):
        inside, parts, found = False, [], False
        for el in p._p.iter():
            if el.tag == qn("w:commentRangeStart") and el.get(qn("w:id")) == comment_id:
                inside = found = True
            elif el.tag == qn("w:commentRangeEnd") and el.get(qn("w:id")) == comment_id:
                inside = False
            elif inside and el.tag == qn("w:t"):
                parts.append(el.text or "")
        if found:
            return "".join(parts), i
    return "", None


def read_comments(path: Path) -> list[Fact]:
    doc = Document(str(path))
    paras = statement_paragraphs(doc)
    index_of = {doc_i: n for n, (doc_i, _t) in enumerate(paras)}
    out: list[Fact] = []
    for c in doc.comments:
        if c.author != AUTHOR:
            continue
        m = _COMMENT_RE.match(c.text.strip())
        if not m or m.group("type") not in FACT_TYPES:
            continue
        fields = {}
        for piece in m.group("body").split(" | "):
            k, _, v = piece.partition("=")
            fields[k.strip()] = v.strip()
        evidence, doc_i = _anchored_text(doc, str(c.comment_id))
        out.append(Fact(m.group("type"), fields.get("name") or fields.get("value", ""), evidence, index_of.get(doc_i, -1) if doc_i is not None else -1, fields.get("rel", "")))
    return sorted(out, key=lambda f: (f.para, f.type, f.value))


class FactsDisagree(Exception):

    def __init__(self, only_sidecar: list[Fact], only_comments: list[Fact]):
        super().__init__(f"sidecar and comments disagree: {len(only_sidecar)} only in the sidecar, {len(only_comments)} only in the comments")
        self.only_sidecar, self.only_comments = only_sidecar, only_comments


def _key(f: Fact) -> tuple[str, str, str, int]:
    return (f.type, _norm(f.value), _norm(f.rel), f.para)


def sidecar_path(docx: Path) -> Path:
    return Path(docx).with_suffix(".facts.json")


def read_facts(docx: Path) -> tuple[list[Fact], str]:
    side = sidecar_path(docx)
    comments = read_comments(docx)
    if not side.exists():
        return comments, "comments"
    sidecar = [Fact(**d) for d in json.loads(side.read_text(encoding="utf-8"))]
    a, b = {_key(f): f for f in sidecar}, {_key(f): f for f in comments}
    if a.keys() != b.keys():
        raise FactsDisagree([a[k] for k in a.keys() - b.keys()], [b[k] for k in b.keys() - a.keys()])
    return sidecar, "both"


def assert_no_comments(path: Path) -> None:
    doc = Document(str(path))
    if list(doc.comments):
        raise AssertionError("a firm statement must carry no comments")
    if any(el.tag in (qn("w:commentRangeStart"), qn("w:commentReference")) for p in doc.paragraphs for el in p._p.iter()):
        raise AssertionError("a firm statement must carry no comment anchors")



_ORDER_NAMES = {"NMO": "non-molestation", "OO": "occupation", "CAO": "child arrangements", "PSO": "prohibited steps", "SIO": "specific issue"}


def order_codes(phrases: Sequence[str]) -> list[str]:
    low = " ".join(phrases).lower().replace("non molestation", "non-molestation")
    return [c for c, name in _ORDER_NAMES.items() if name in low]


def firm_inputs(facts: Sequence[Fact], record_orders: Sequence[str] = ()) -> dict[str, Any]:
    from onboarding.notice_of_acting import minors_line

    def first(t: str) -> str:
        return next((f.value for f in facts if f.type == t), "")

    names: list[str] = []
    for f in facts:
        if f.type == "child" and f.value.lower() not in [n.lower() for n in names]:
            names.append(f.value)
    kind, start, end = first("relationship_kind"), first("relationship_start"), first("relationship_end")
    phrase = kind
    if kind and start and end:
        phrase = f"{kind}, from {start} until {end}"
    elif kind and start:
        phrase = f"{kind}, from {start}"
    elif kind and end:
        phrase = f"{kind}, until {end}"
    stated = order_codes([f.value for f in facts if f.type == "orders_asked"])
    return {
        "minors": minors_line("; ".join(names)),
        "relationship_phrase": phrase,
        "relationship_start_stated": bool(start),
        "relationship_end_stated": bool(end),
        "orders": stated or [c for c in _ORDER_NAMES if c in {str(x).upper() for x in record_orders}],
        "orders_source": "statement" if stated else "record",
        "respondent": first("respondent"),
        "address_withheld": any(f.type == "address_withheld" for f in facts),
    }


def read_statement(source: Path, output: Path, runner: Callable[[str], tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    paras = statement_paragraphs(Document(str(source)))
    claims, meta = extract(paras, runner)
    facts, drops = verify(claims, paras)
    info = write_comments(source, output, facts, paras)
    return {"claims": len(claims), "facts": len(facts), "dropped": drops, "comments": info["comments"], "meta": meta}
