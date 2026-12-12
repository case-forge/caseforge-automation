from __future__ import annotations

import re
from typing import Any

_MONTHS = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_FULL_DATE = (
    r"\d{1,2}(?:st|nd|rd|th)?\s*[./\-]\s*\d{1,2}\s*[./\-]\s*\d{2,4}"
    r"|\d{4}\s*-\s*\d{1,2}\s*-\s*\d{1,2}"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTHS}\b\.?,?\s+\d{{2,4}}"
)
_MONTH_YEAR = rf"\b{_MONTHS}\b\.?,?\s+\d{{4}}\b"
_DATE_RE = re.compile(rf"(?<![\d.])(?:{_FULL_DATE})(?![\d])|{_MONTH_YEAR}", re.IGNORECASE)
_LABEL_RE = re.compile(r"CHILDREN\s*:?", re.IGNORECASE)
_NEXT_LABEL = r"(?=\s+(?!PR\b)[A-Z][A-Z/ ]{2,30}\s*:|\s*$)"
_NONE_RE = re.compile(r"^\W*(?:n\s*/?\s*a|none|nil|no|nobody|zero|0|-+)\W*$", re.IGNORECASE)
_NOISE_RE = re.compile(
    r"\b(?:twins?|triplets?|quads?|quadruplets?|quintuplets?|both|all|children|child|kids?|"
    r"born|dob|d\.o\.b\.?|aged?\s+\d{1,2}|\d{1,2}\s*(?:years?|yrs?|y/?o)\s*(?:old)?|boys?|girls?|sons?|daughters?)\b",
    re.IGNORECASE,
)
_NOTE_RE = re.compile(r"\s-\s*(?:gender|sex|pr|parental[^:]*|dob|age)\s*:[^&;|,\n]*", re.IGNORECASE)
_GENDER_RE = re.compile(r"(?:gender|sex)\s*:\s*(\w+)|\((male|female|m|f|boy|girl)\)", re.IGNORECASE)
_PR_RE = re.compile(r"\bPR\s*:\s*(\w+)", re.IGNORECASE)
_NOTE_WORD = r"(?:male|female|m|f|boy|girl|son|daughter|yes|no|both)"
_BARE_PR_RE = re.compile(rf"(?<![\w])[-\u2013]\s*(?:{_NOTE_WORD}\s+)?PR\b(?!\s*:)", re.IGNORECASE)
_BARE_PR_LEAD_RE = re.compile(rf"^\s*[-\u2013]\s*(?:{_NOTE_WORD}\s+)?PR\b(?:\s*:\s*(\w+))?", re.IGNORECASE)
_BARE_PR_TAIL_RE = re.compile(r"^[\s\-\u2013,&;|/+.]*PR[\s.]*$", re.IGNORECASE)
_MARKER_WORDS = {"pr", "p.r", "p.r."}
_SPLIT_RE = re.compile(r"\s*(?:,|&|/|\+|;|\||\band\b|\n)\s*", re.IGNORECASE)
_COUNT_RE = re.compile(r"^\s*(?:\d{1,2}|one|two|three|four|five|six)\s*(?:children|kids|child)\b[\s:\-\u2013(]*|^\s*\d{1,2}\s*[:(]\s*", re.IGNORECASE)


def children_field(text: str) -> str:
    flat = re.sub(r"\s+", " ", str(text or "").replace("\u00a0", " ")).strip()
    match = _LABEL_RE.search(flat)
    if not match:
        return ""
    tail = flat[match.end():]
    end = re.search(_NEXT_LABEL, tail)
    return (tail[: end.start()] if end else tail).strip()


def _capitalise(word: str) -> str:
    return word[:1].upper() + word[1:] if word and word == word.lower() else word


def _clean_name(token: str) -> str:
    token = re.sub(r"[^\w'\-.\s]", " ", token)
    words = [_capitalise(w.strip(".")) for w in token.split() if re.search(r"[^\W\d_]", w)]
    return " ".join(words) if 0 < len(words) <= 4 else ""


def _iso(date_text: str) -> tuple[str, str]:
    import field_shapes

    text = " ".join(date_text.replace(",", " ").split())
    iso = field_shapes.parse_dob(text)
    if iso:
        return iso, ""
    if re.fullmatch(rf"{_MONTHS}\.?\s+\d{{4}}", text, re.IGNORECASE):
        return "", f"born {text}"
    return "", ""


def parse(text: str) -> list[dict[str, str]]:
    field = children_field(text) if _LABEL_RE.search(str(text or "")) else str(text or "")
    field = re.sub(r"\s+", " ", field.replace("\u00a0", " ")).strip()
    field = _COUNT_RE.sub("", field)
    if not field or _NONE_RE.match(field) or _BARE_PR_TAIL_RE.match(field):
        return []
    field = re.sub(rf"\(\s*(?:born|dob|b\.?)?\s*({_FULL_DATE}|{_MONTH_YEAR})\s*\)", r"\1", field, flags=re.IGNORECASE)
    dates = list(_DATE_RE.finditer(field))
    if dates and dates[0].start() <= 2:
        bounds = [m.start() for m in dates] + [len(field)]
        segments = [(field[a:b], field[a : a + len(dates[i].group(0))]) for i, (a, b) in enumerate(zip(bounds, bounds[1:]))]
        segments = [(seg.replace(date, "", 1), date) for seg, date in segments]
    else:
        segments, start = [], 0
        for m in dates:
            segments.append((field[start : m.start()], m.group(0)))
            start = m.end()
        tail = field[start:]
        if _BARE_PR_TAIL_RE.match(tail) and segments:
            segments[-1] = (segments[-1][0] + " - PR", segments[-1][1])
        elif tail.strip(" ,&;|/+-.") :
            segments.append((tail, ""))
    marked: dict[int, str] = {}
    for i in range(1, len(segments)):
        lead = _BARE_PR_LEAD_RE.match(segments[i][0])
        if lead:
            marked[i - 1] = lead.group(1) or "PR"
            rest = segments[i][0][lead.end():]
            segments[i] = ("", "") if (i == len(segments) - 1 and not segments[i][1]) else (rest, segments[i][1])
    segments = [seg for seg in segments if seg[0].strip() or seg[1]]
    children: list[dict[str, str]] = []
    for index, (seg, date) in enumerate(segments):
        gender = next((g for m in _GENDER_RE.finditer(seg) for g in m.groups() if g), "")
        pr = next((m.group(1) for m in _PR_RE.finditer(seg)), "")
        if not pr and index in marked:
            pr = marked[index]
        elif not pr and _BARE_PR_RE.search(seg):
            pr = "PR"
        seg = _BARE_PR_RE.sub(" ", seg)
        seg = _NOTE_RE.sub(" ", seg)
        seg = re.sub(r"\((?:male|female|m|f|boy|girl|twins?|twin|triplets?)\)", " ", seg, flags=re.IGNORECASE)
        seg = _NOISE_RE.sub(" ", seg)
        names = [n for n in (_clean_name(t) for t in _SPLIT_RE.split(seg)) if n and n.lower() not in _MARKER_WORDS and n.split()[0].lower() not in _MARKER_WORDS]
        if not names:
            continue
        iso, note = _iso(date) if date else ("", "")
        for i, name in enumerate(names):
            if len(name.split()) == 1:
                after = [n.split()[-1] for n in names[i + 1 :] if len(n.split()) > 1]
                before = [n.split()[-1] for n in names[:i] if len(n.split()) > 1]
                surname = (after or before or [""])[0 if after else -1]
                name = f"{name} {surname}".strip()
            children.append({"name": name, "dob": iso, "gender": gender.capitalize(), "parental_responsibility": pr, "notes": note})
    return children


def compact(name: Any) -> str:
    return re.sub(r"[^a-z]", "", str(name or "").lower())


def _capitalise_run(run: str) -> str:
    low = run.lower()
    if low.startswith("mc") and len(low) > 3:
        return "Mc" + low[2:].capitalize()
    return low.capitalize()


def display_name(name: Any) -> str:
    def word(w: str) -> str:
        if not (w.isupper() or w.islower()):
            return w
        return re.sub(r"[^\W\d_]+", lambda m: _capitalise_run(m.group(0)), w)

    return " ".join(word(w) for w in str(name or "").split())


PLACEHOLDER_CHILD = "Unnamed child"
PLACEHOLDER_SQL = "LOWER(COALESCE(child_name, '')) NOT LIKE 'unnamed child%'"
_PLACEHOLDER_RE = re.compile(r"^\s*unnamed\s+child(?:\s+\d+)?\s*$", re.IGNORECASE)


def placeholder_child_name(number: int) -> str:
    return f"{PLACEHOLDER_CHILD} {int(number)}"


def is_placeholder_child(name: Any) -> bool:
    return bool(_PLACEHOLDER_RE.match(str(name or "")))


def stated_child_count(field_text: str) -> int | None:
    field = str(field_text or "").strip()
    if not field:
        return None
    if _NONE_RE.match(field):
        return 0
    if _DATE_RE.search(field):
        return None
    found = re.match(r"^(\d{1,2})(?:\s*[-\u2013:(].*)?$", field)
    return int(found.group(1)) if found else None


_MARKER_NAME_RE = re.compile(r"^\s*p\.?\s?r\.?(?:\s|$)", re.IGNORECASE)


def is_marker_name(name: Any) -> bool:
    return bool(_MARKER_NAME_RE.match(str(name or "")))


def tidy_children(rows: list[dict[str, Any]], name_key: str = "child_name", dob_key: str = "dob_iso") -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        row = dict(row)
        if is_marker_name(row.get(name_key)):
            continue
        match = next(
            (
                kept for kept in out
                if compact(kept.get(name_key)) == compact(row.get(name_key)) and compact(row.get(name_key))
                and not (kept.get(dob_key) and row.get(dob_key) and kept[dob_key] != row[dob_key])
            ),
            None,
        )
        if match is None:
            out.append(row)
            continue
        if len(str(row.get(name_key) or "").split()) < len(str(match.get(name_key) or "").split()):
            match[name_key] = row[name_key]
        for key, value in row.items():
            if value not in (None, "") and match.get(key) in (None, ""):
                match[key] = value
    for row in out:
        if row.get(name_key):
            row[name_key] = display_name(row[name_key])
    return out


def _key(name: str) -> tuple[str, str]:
    words = re.sub(r"[^a-z\s'\-]", "", str(name or "").lower()).split()
    return (words[0] if words else "", words[-1] if len(words) > 1 else "")


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if compact(a.get("name")) and compact(a.get("name")) == compact(b.get("name")):
        return True
    (fa, sa), (fb, sb) = _key(a.get("name")), _key(b.get("name"))
    return bool(fa) and fa == fb and (not sa or not sb or sa == sb)


def reconcile(model: list[dict[str, str]], parsed: list[dict[str, str]]) -> tuple[list[dict[str, str]], list[str]]:
    out = [dict(c) for c in model]
    notes: list[str] = []
    clashes = 0
    matched: set[int] = set()
    loose: list[dict[str, str]] = []
    for child in parsed:
        index = next((i for i, m in enumerate(out) if i not in matched and _same(m, child)), None)
        if index is None:
            loose.append(child)
            continue
        matched.add(index)
        match = out[index]
        if not match.get("dob") and child.get("dob"):
            match["dob"] = child["dob"]
        elif match.get("dob") and child.get("dob") and match["dob"] != child["dob"]:
            clashes += 1
        if compact(match.get("name")) != compact(child.get("name")) and len(str(match.get("name") or "").split()) < len(str(child.get("name") or "").split()):
            match["name"] = child["name"]
    unmatched_model = [i for i in range(len(out)) if i not in matched]
    paired = min(len(unmatched_model), len(loose))
    added = loose[paired:]
    out.extend(dict(c) for c in added)
    if paired:
        notes.append(f"{paired} child(ren) are spelt differently in the intro's CHILDREN line and the extracted list: check")
    if added:
        notes.append(f"{len(added)} child(ren) named in the intro's CHILDREN line were missing from the extracted list and were added")
    if clashes:
        notes.append(f"{clashes} child(ren) have a different date of birth in the intro's CHILDREN line than in the extracted list: check")
    return out, notes
