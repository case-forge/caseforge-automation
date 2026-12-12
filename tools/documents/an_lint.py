from __future__ import annotations

import dataclasses
import difflib
import io
import re
from typing import Any, Callable

import docx

import order_codes
from docx.oxml.ns import qn

from documents import draft_attendance_note_goose as drafter
from documents import note_proofread

HEADINGS = (
    ("activity", "Activity:"),
    ("instructions_received", "Instructions received / matters considered:"),
    ("advice_given", "Advice given:"),
    ("action_agreed", "Action agreed:"),
)
NARRATIVE = ("instructions_received", "advice_given", "action_agreed")
ACTIVITY_TODO_HEADINGS = (
    ("activity", "Activity:"),
    ("to_do", "To do:"),
)
PAPER_KINDS = ("perusal", "preparation", "letter_in", "letter_out")
_BLANK = {"none", "none recorded", "n/a", "nil", ""}


def _is_blank(text: str) -> bool:
    return str(text or "").strip().rstrip(".").strip().lower() in _BLANK

def abbreviate(text: str) -> str:
    return order_codes.abbreviate_order_names(text)


@dataclasses.dataclass
class ParsedNote:
    header: dict[str, str]
    style: str
    fields: dict[str, str]
    body_paragraphs: int


def _cell_pairs(document: Any) -> dict[str, str]:
    header: dict[str, str] = {}
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                key, sep, value = cell.text.partition(":")
                if sep and key.strip():
                    header[key.strip().lower()] = value.strip()
    return header


def _body(document: Any) -> list[Any]:
    return [p for p in document.paragraphs if p.text.strip() and p.text.strip().upper() != "ATTENDANCE NOTE"]


def parse(data: bytes) -> ParsedNote:
    document = docx.Document(io.BytesIO(data))
    paragraphs = _body(document)
    labels = {label: key for key, label in (*HEADINGS, *ACTIVITY_TODO_HEADINGS)}
    fields: dict[str, str] = {}
    current = ""
    for paragraph in paragraphs:
        text = paragraph.text.strip()
        if text in labels:
            current = labels[text]
            fields.setdefault(current, "")
        elif current:
            fields[current] = (fields[current] + " " + text).strip()
        else:
            fields["note"] = (fields.get("note", "") + " " + text).strip()
    if "to_do" in fields and not any(k in fields for k in NARRATIVE):
        style = "activity_todo"
    elif any(k in fields for k in ("activity",) + NARRATIVE):
        style = "structured"
    else:
        style = "free" if fields.get("note") else "empty"
    return ParsedNote(_cell_pairs(document), style, fields, len(paragraphs))


def existing_narrative(note: ParsedNote) -> dict[str, str]:
    if note.style == "activity_todo":
        activity, to_do = note.fields.get("activity", ""), note.fields.get("to_do", "")
        return {"instructions_received": "" if _is_blank(activity) else activity, "advice_given": "",
                "action_agreed": "" if _is_blank(to_do) else to_do}
    if note.style == "structured":
        return {k: ("" if _is_blank(note.fields.get(k, "")) else note.fields.get(k, "")) for k in NARRATIVE}
    return {"instructions_received": note.fields.get("note", ""), "advice_given": "", "action_agreed": ""}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", text.lower()).strip()


def _name_match(line: str, client_name: str) -> bool:
    want = _norm(client_name).split()
    got = _norm(line).split()
    if not want or not got:
        return False
    if difflib.SequenceMatcher(None, " ".join(got[: len(want)]), " ".join(want)).ratio() >= 0.85:
        return True
    surname_ok = any(difflib.SequenceMatcher(None, g, want[-1]).ratio() >= 0.85 for g in got)
    first_ok = any(g[:1] == want[0][:1] and difflib.SequenceMatcher(None, g, want[0]).ratio() >= 0.7 for g in got)
    return surname_ok and first_ok


def split_label(raw: str, client_name: str) -> tuple[str, list[str]]:
    name = _norm(client_name)
    parts = name.split()
    if not parts:
        return raw.strip(), []
    kept: list[str] = []
    labels: list[str] = []
    fillers = {"again", "re", "ref", "matter", "client", "mr", "mrs", "ms", "miss"}
    for line in raw.strip().splitlines():
        text = line.strip()
        words = _norm(text).split()
        if not words:
            continue
        leftover = [w for w in words if not any(difflib.SequenceMatcher(None, w, p).ratio() >= 0.8 for p in parts)]
        if not leftover or all(w in fillers for w in leftover):
            labels.append(text)
            continue
        head = re.match(r"^\W*" + r"\W+".join(re.escape(w) for w in text.split()[: len(parts)]) + r"\W*(?:[-:\u2013\u2014]\s+)(.+)$", text)
        if head and difflib.SequenceMatcher(None, _norm(" ".join(text.split()[: len(parts)])), name).ratio() >= 0.8:
            labels.append(" ".join(text.split()[: len(parts)]))
            kept.append(head.group(1).strip())
            continue
        kept.append(text)
    text = "\n".join(kept).strip()
    first = re.match(r"^\s*([^.!?\n]{1,40}?)[.!?]\s+(\S.*)$", text, re.S)
    if first and len(first.group(1).split()) <= 4 and _name_match(first.group(1), client_name):
        labels.append(first.group(1).strip())
        text = first.group(2).strip()
    return text, labels


_CALL_WORDS = re.compile(r"\b(call(?:ed|s|ing)?|rang|phoned?|telephon\w*|spoke|speak\w*|voicemail)\b", re.I)


def is_call(filename: str, old_activity: str, content: str) -> bool:
    return bool(re.search(r"[-)]\s*call\b", (filename or "").lower()) or _CALL_WORDS.search(old_activity or "") or _CALL_WORDS.search(content or ""))


_PARTY_PHRASES = {
    "client": "the client", "court": "the court", "chambers": "chambers", "counsel": "counsel", "respondent": "the respondent",
    "opponent": "the opponent", "gp": "the GP", "school": "the school", "fee earner": "a fee earner", "other side's solicitor": "the other side's solicitor", "prison": "the prison",
    "police": "the police", "local authority": "the local authority", "court query": "the court",
}


def party_from_filename(name: str) -> tuple[str, bool]:
    match = re.search(r"\)\s*\(([^()]*(?:\([^()]*\))?[^()]*)\)", name or "") or re.search(r"^[^(]*\([^)]*\)\s*\(([^)]*)\)", name or "")
    token = (match.group(1) if match else "").strip()
    key = token.lower()
    phrase = _PARTY_PHRASES.get(key)
    if not phrase and key.startswith("client"):
        phrase = _PARTY_PHRASES["client"]
    if not phrase:
        for known in ("local authority", "police", "prison"):
            if known in key:
                phrase = _PARTY_PHRASES[known]
                break
    if not phrase and token:
        phrase = ("a " if key.startswith("third party") else "") + token
    return phrase or "", bool(re.search(r"[-)]\s*call\b", (name or "").lower()))


@dataclasses.dataclass
class Result:
    action: str
    reasons: list[str]
    existing_faithful: bool | None
    proposed: dict[str, str]
    header_fixes: dict[str, str]
    labels_removed: list[str]
    content: str = ""
    todos: list[Any] = dataclasses.field(default_factory=list)


def header_fixes(header: dict[str, str], matter: dict[str, Any] | None, party: str) -> tuple[dict[str, str], list[str]]:
    fixes: dict[str, str] = {}
    flags: list[str] = []
    shown = header.get("matter", "")
    if abbreviate(shown) != shown:
        fixes["matter"] = abbreviate(shown)
    if matter is None:
        return fixes, []
    ref = (matter.get("company_reference") or "").strip()
    if ref and header.get("case ref", "").strip() != ref:
        fixes["case ref"] = ref
    phone = re.sub(r"\D", "", matter.get("phone") or "")
    tel_key = "venue /tel" if "venue /tel" in header else "tel"
    tel = re.sub(r"\D", "", header.get(tel_key, ""))
    if phone and not tel and party == "the client":
        fixes[tel_key] = matter.get("phone", "")
    elif phone and tel and party == "the client" and tel != phone:
        flags.append(f"Tel {header.get(tel_key, '')!r} differs from the client's number on record")
    if not header.get("time engaged", "").strip() or "not recorded" in header.get("time engaged", "").lower():
        flags.append("time engaged is not recorded (billing: not changed)")
    return fixes, flags


_FILENAME_KINDS = (("letter out", "letter_out"), ("letter in", "letter_in"), ("perusal", "perusal"), ("preparation", "preparation"))
_RECLASSIFY_RE = re.compile(r"\b(prepared|drafted|compiled|made|wrote|sent|posted|read|reviewed|perused)\b[^.]{0,40}\b(docs?|documents?|bundle|letter|order|statement)\b", re.I)
_CODE_WRITTEN_RE = re.compile(r"^\s*(Perusal of the letter in from|Preparation of the letter out to|Letter in from|Letter out to)\b", re.I)
MAX_CHARS = 12_000


def kind_of(filename: str, recorded: str | None, old_activity: str, content: str) -> str:
    if recorded:
        return recorded
    lowered = (filename or "").lower()
    for token, kind in _FILENAME_KINDS:
        if token in lowered:
            return kind
    return "call" if is_call(filename, old_activity, content) else "letter_out"


_APP_USER_NAMES = frozenset({"sharepoint app"})


def _saved_by_a_person(version: dict[str, Any]) -> bool:
    user = (version.get("lastModifiedBy") or {}).get("user")
    if not user:
        return False
    return str(user.get("displayName") or "").strip().lower() not in _APP_USER_NAMES


def hand_edited(versions: list[dict[str, Any]] | None, note: ParsedNote | None = None) -> bool:
    if note is not None and not any(existing_narrative(note).values()):
        return False
    return any(_saved_by_a_person(v) for v in (versions or []))


def lint(data: bytes, original: str, filename: str, matter: dict[str, Any] | None, ask: Callable[[str], str], *,
         recorded_kind: str | None = None, party_override: str = "", facts: list[str] | None = None,
         versions: list[dict[str, Any]] | None = None) -> Result:
    note = parse(data)
    if hand_edited(versions, note):
        return Result("skip", ["a person has edited the file: never touched"], None, {}, {}, [], original)
    party, _filename_call = party_from_filename(filename)
    party = party_override or party
    if note.style == "activity_todo" and any(existing_narrative(note).values()):
        fixes, flags = header_fixes(note.header, matter, party)
        kept = {key: note.fields.get(key, "") for key, _label in ACTIVITY_TODO_HEADINGS}
        return Result("replace" if fixes else "ok", ["Activity and To do note: body not changed", *flags], None, kept, fixes, [], original)
    content, labels = split_label(original, note.header.get("client", ""))
    if not content:
        return Result("flag", ["the input has nothing but the client's name"], None, {}, {}, labels, original)
    kind = kind_of(filename, recorded_kind, note.fields.get("activity", ""), content)
    if kind in PAPER_KINDS:
        guessed = not recorded_kind and not any(token in (filename or "").lower() for token, _kind in _FILENAME_KINDS)
        return _lint_paper_note(note, content, labels, kind, party, matter, ask, facts, guessed)
    if len(content) > MAX_CHARS:
        return Result("flag", [f"the input is {len(content)} characters, too long for a model: left as it is"], None, {}, {}, labels, content)
    if kind != "call" and _CODE_WRITTEN_RE.match(content):
        return Result("ok", ["written by the system in code: not changed"], None, {}, {}, labels, content)
    if kind == "call" and not party:
        party = "the client"
    result = note_proofread.proofread(note_proofread.split_sentences(content), ask, facts)
    fields = {key: abbreviate(value) for key, value in result.fields().items()}
    if kind != "call":
        fields["instructions_received"] = " ".join(v for v in (fields["instructions_received"], fields["advice_given"]) if v)
        fields["advice_given"] = ""
    proposed = {"activity": drafter._activity_line(kind, party), **fields}
    reasons = list(result.flags)
    if _RECLASSIFY_RE.search(content) and kind == "call" and not _CALL_WORDS.search(content):
        reasons.append("reads as preparing or reading papers rather than a call: a person decides whether it is a perusal or preparation")
    old = existing_narrative(note)
    old_problems = note_proofread.sentence_violations(content, " ".join(old.values())) if any(old.values()) else ["the note has no body"]
    fixes, flags = header_fixes(note.header, matter, party)
    reasons += flags
    def _blank(text: str) -> str:
        return "" if _norm(text) in {"none", "na", "nil"} else _norm(text)

    changed = note.style != "structured" or any(
        _blank(proposed.get(k, "")) != _blank(note.fields.get(k, "")) for k in ("activity",) + NARRATIVE)
    if all(item.as_typed for item in result.items):
        return Result("flag", reasons or ["the model's reply failed the check"], not old_problems, proposed, fixes, labels, content, result.todos)
    return Result("replace" if (changed or fixes) else "ok", reasons, not old_problems, proposed, fixes, labels, content, result.todos)


def _lint_paper_note(note: ParsedNote, content: str, labels: list[str], kind: str, party: str, matter: dict[str, Any] | None,
                     ask: Callable[[str], str], facts: list[str] | None, guessed: bool = False) -> Result:
    if _CODE_WRITTEN_RE.match(content):
        return Result("ok", ["written by the system in code: not changed"], None, {}, {}, labels, content)
    fixes, flags = header_fixes(note.header, matter, party)
    if guessed:
        flags.append("the kind is a guess (not recorded, not in the file name): a person checks it is a perusal or preparation")
    if drafter.is_pasted_document(content):
        proposed = drafter.activity_todo(kind, party)
        return Result("replace", ["a pasted document: the Activity line stands alone and the original stays on file", *flags],
                      None, proposed, fixes, labels, content)
    if len(content) > MAX_CHARS:
        return Result("flag", [f"the input is {len(content)} characters, too long for a model: left as it is", *flags], None, {}, fixes, labels, content)
    result = note_proofread.proofread(note_proofread.split_sentences(content), ask, facts)
    fields = {key: abbreviate(value) for key, value in result.fields().items()}
    proposed = drafter.activity_todo(kind, party, fields)
    reasons = list(result.flags) + flags
    old = existing_narrative(note)
    old_problems = note_proofread.sentence_violations(content, " ".join(old.values())) if any(old.values()) else ["the note has no body"]
    if all(item.as_typed for item in result.items):
        return Result("flag", reasons or ["the model's reply failed the check"], not old_problems, proposed, fixes, labels, content, result.todos)
    return Result("replace", ["proposed as Activity and To do", *reasons], not old_problems, proposed, fixes, labels, content, result.todos)


def render(data: bytes, result: Result) -> bytes:
    document = docx.Document(io.BytesIO(data))
    for key, value in result.header_fixes.items():
        for table in document.tables:
            for row in table.rows:
                for cell in row.cells:
                    label, sep, _old = cell.text.partition(":")
                    if sep and label.strip().lower() == key:
                        paragraph = cell.paragraphs[0]
                        runs = paragraph.runs
                        if runs:
                            runs[0].text = f"{label}: {value}"
                            for run in runs[1:]:
                                run.text = ""
    body = _body(document)
    for paragraph in body:
        paragraph._element.getparent().remove(paragraph._element)
    headings = ACTIVITY_TODO_HEADINGS if "to_do" in result.proposed else HEADINGS
    for key, label in headings:
        heading = document.add_paragraph()
        heading.add_run(label).bold = True
        value = result.proposed.get(key, "").strip()
        document.add_paragraph(value or ("None." if headings is ACTIVITY_TODO_HEADINGS else "None"))
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()
