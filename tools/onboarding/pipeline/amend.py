from __future__ import annotations

import io
import json
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable
from documents import doc_properties

CallModel = Callable[[str, str, str], str]

JOB_ITEMS, JOB_FACTS, JOB_EDIT, JOB_SAME, JOB_NEW = "items", "facts", "edit", "same_fact", "new_paragraph"
JOBS = (JOB_ITEMS, JOB_FACTS, JOB_EDIT, JOB_SAME, JOB_NEW)
ROLE_SMALL, ROLE_LARGE = "small", "large"
JOB_ROLES = {JOB_ITEMS: ROLE_SMALL, JOB_FACTS: ROLE_SMALL, JOB_SAME: ROLE_SMALL, JOB_EDIT: ROLE_LARGE, JOB_NEW: ROLE_LARGE}

EDIT, ADDITION, REMOVAL, QUESTION, ADVICE = "edit", "addition", "removal", "question_to_solicitor", "asks_advice"
ITEM_TYPES = (EDIT, ADDITION, REMOVAL, QUESTION, ADVICE)
ACTIONABLE = (EDIT, ADDITION, REMOVAL)
FACT_FIELDS = ("event", "date", "who", "what", "where", "crime_ref", "outcome", "residence_claim")

FLAG_REVIEW, FLAG_EDITORIAL, FLAG_ASKED_AGAIN, FLAG_OFTEN, FLAG_MERGED, FLAG_FACTS = (
    "review", "editorial", "asked_again", "changed_often", "merged", "facts_unread",
)
OFTEN_ROUNDS = 3
KEPT_SHARE = 0.75
MERGED_SHARE = 0.8
MAX_CANDIDATES = 6
LOCATE_MIN_SHARED = 2
MAX_LOCATE_ASKS = 5
MAX_WORKERS = 6

_NUMBER_RE = re.compile(r"^\s*(\d{1,3})[.)]\s+")
_LETTER_RE = re.compile(r"^\s*\(?([a-zA-Z])[.)]\s+")
_SUB_KEY_RE = re.compile(r"^\s*(\d{1,3})\s*\(\s*([a-zA-Z])\s*\)\s*$")
_WORD_RE = re.compile(r"[a-z0-9']+")
_SENTENCE_RE = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])")
_QUOTED_RE = re.compile(r"[\"“”‘’']([^\"“”‘’']{2,200})[\"“”‘’']")
_STOP = frozenset(
    "the a an and or but of to in on at for with from by as is was were be been being it its this that these those "
    "he she they them his her their him i me my we our you your there here then than so not no yes do did does done "
    "have has had will would could should can may might also just very about into onto over under after before when "
    "while which who whom what where why how all any some more most other such only own same too again further once "
    "said says say told tell paragraph para please change changes changed instead should actually".split()
)
_MONTHS = {m: i for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"), 1
)}
_MONTHS.update({k[:3]: v for k, v in list(_MONTHS.items())})
_MONTHS["sept"] = 9

EDITORIAL_PHRASES = (
    "this shows", "this proves", "which shows", "which proves", "it is clear", "clearly", "obviously", "demonstrates",
    "it is obvious", "there is no doubt", "undoubtedly", "evidently", "plainly", "of course", "needless to say",
)
EDITORIAL_WORDS = (
    "evil", "monster", "monstrous", "cruel", "vile", "disgusting", "horrific", "horrendous", "appalling", "despicable",
    "sadistic", "narcissist", "narcissistic", "psychopath", "manipulative", "vicious", "wicked", "terrifying",
    "unforgivable", "shocking", "outrageous", "deliberately",
)


class AmendError(RuntimeError):
    pass




PINNED_ROLES = {
    "planner": "amend_planner",
    "worker": "amend_worker",
    "questioner": "amend_questioner",
    "editor": "amend_editor",
    "critic": "amend_critic",
    "judge": "amend_judge",
}
PINNED_MAX_TOKENS = 30000
WORKER_MAX_TOKENS = 8000
PINNED_TIMEOUT = 240
MIN_OUTPUT_TOKENS = 2000
SMALL_MAX_TOKENS = 4000
LARGE_MAX_TOKENS = 30000


def output_tokens(prompt: str) -> int:
    return max(MIN_OUTPUT_TOKENS, min(LARGE_MAX_TOKENS, len(str(prompt or "")) // 3 + 1500))


def pinned_model(role: str) -> str:
    import model_backend

    return model_backend.model_for_role(PINNED_ROLES[role], backend="openrouter")


COST_LOG: list[dict[str, Any]] | None = None


def openrouter_call(job: str, role: str, prompt: str) -> str:
    import model_backend

    if role in PINNED_ROLES:
        answer = model_backend.run_model(
            PINNED_ROLES[role], prompt, backend="openrouter", model=pinned_model(role), timeout=PINNED_TIMEOUT,
            max_tokens=WORKER_MAX_TOKENS if role in ("worker", "questioner") else PINNED_MAX_TOKENS, route_reason=f"caseflow_amend_{job}",
        )
    else:
        tokens = output_tokens(prompt)
        large = role == ROLE_LARGE or tokens > SMALL_MAX_TOKENS
        model_role = model_backend.ROLE_AMEND_LARGE if large else model_backend.ROLE_AMEND_SMALL
        answer = model_backend.run_model(
            model_role, prompt, backend="openrouter", timeout=PINNED_TIMEOUT if large else 90, max_tokens=tokens, route_reason=f"caseflow_amend_{job}",
        )
    if COST_LOG is not None:
        usage = getattr(answer, "usage", None) or {}
        COST_LOG.append({
            "job": job, "model": getattr(answer, "model", ""), "ok": bool(getattr(answer, "ok", False)),
            "cost": float(usage.get("estimated_cost_usd") or 0.0), "seconds": round(float(getattr(answer, "elapsed_seconds", 0.0) or 0.0), 1),
            "error": "" if getattr(answer, "ok", False) else "; ".join(a.error for a in getattr(answer, "attempts", []) or [])[:300],
        })
    if not getattr(answer, "ok", False) or not str(getattr(answer, "text", "") or "").strip():
        raise RuntimeError(f"the model gave no answer for {job}")
    return str(answer.text)


def _json(text: str) -> Any:
    raw = str(text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I)
    try:
        return json.loads(raw)
    except ValueError:
        pass
    starts = [i for i in (raw.find("{"), raw.find("[")) if i >= 0]
    if not starts:
        raise ValueError("no JSON in the answer")
    start = min(starts)
    end = max(raw.rfind("}"), raw.rfind("]"))
    return json.loads(raw[start : end + 1])


def _ask(call: CallModel, job: str, prompt: str) -> str:
    return str(call(job, JOB_ROLES[job], prompt) or "")




def normalise(text: str) -> str:
    text = str(text or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip().lower()


def words(text: str) -> list[str]:
    return _WORD_RE.findall(normalise(text))


def _stem(word: str) -> str:
    for tail in ("ing", "ed", "es", "s"):
        if len(word) > len(tail) + 3 and word.endswith(tail):
            return word[: -len(tail)]
    return word


def content_words(text: str) -> set[str]:
    return {_stem(w) for w in words(text) if len(w) > 2 and w not in _STOP}


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_RE.split(str(text or "").strip()) if s.strip()]


def share_present(sentence: str, text: str) -> float:
    mine = words(sentence)
    if not mine:
        return 1.0
    pool = words(text)
    counts: dict[str, int] = {}
    for w in pool:
        counts[w] = counts.get(w, 0) + 1
    hit = 0
    for w in mine:
        if counts.get(w, 0) > 0:
            counts[w] -= 1
            hit += 1
    return hit / len(mine)


def similarity(a: str, b: str) -> float:
    sa, sb = content_words(a), content_words(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def quoted(text: str) -> list[str]:
    return [q.strip() for q in _QUOTED_RE.findall(str(text or "")) if q.strip()]


def strip_number(text: str) -> str:
    return _NUMBER_RE.sub("", str(text or ""), count=1).strip()




def statement_paragraphs(docx_bytes: bytes) -> list[dict[str, Any]]:
    from docx import Document

    doc = Document(io.BytesIO(docx_bytes))
    out = []
    for index, paragraph in enumerate(doc.paragraphs):
        found = _NUMBER_RE.match(paragraph.text or "")
        if found:
            out.append({"para": int(found.group(1)), "text": strip_number(paragraph.text), "index": index})
    return out


def lettered_points(docx_bytes: bytes) -> list[dict[str, Any]]:
    from docx import Document

    doc = Document(io.BytesIO(docx_bytes))
    found_rows: list[dict[str, Any]] = []
    parent = None
    for index, paragraph in enumerate(doc.paragraphs):
        text = paragraph.text or ""
        number = _NUMBER_RE.match(text)
        if number:
            parent = int(number.group(1))
            continue
        letter = _LETTER_RE.match(text)
        if letter and parent is not None:
            found_rows.append({"para": parent, "sub": letter.group(1).lower(), "text": text[letter.end():].strip(), "index": index})
    seen: dict[tuple[int, str], int] = {}
    for row in found_rows:
        key = (row["para"], row["sub"])
        seen[key] = seen.get(key, 0) + 1
    return [r for r in found_rows if seen[(r["para"], r["sub"])] == 1]


def sub_key(value: Any) -> tuple[int, str] | None:
    found = _SUB_KEY_RE.match(value) if isinstance(value, str) else None
    return (int(found.group(1)), found.group(2).lower()) if found else None


def join_breaks(text: str) -> str:
    return re.sub(r"[ \t]*[\r\n\u2028\u2029\x0b]+[ \t]*", " ", str(text or "")).strip()


def opening_line(docx_bytes: bytes) -> str:
    from docx import Document

    from documents import ws_cleanup

    paragraph = ws_cleanup._opening_paragraph(Document(io.BytesIO(docx_bytes)))
    return (paragraph.text or "").strip() if paragraph is not None else ""


def _has_picture(paragraph) -> bool:
    return bool(paragraph._p.xpath(".//w:drawing | .//w:pict"))


def _set_body_text(paragraph, new_text: str, prefix_re: re.Pattern[str] = _NUMBER_RE) -> None:
    full = paragraph.text or ""
    found = prefix_re.match(full)
    prefix_len = len(found.group(0)) if found else 0
    body_runs, seen_text = [], 0
    for run in paragraph.runs:
        if seen_text + len(run.text or "") > prefix_len and (run.text or "").strip():
            body_runs.append(run)
        seen_text += len(run.text or "")
    mixed_bold = len({bool(r.bold) for r in body_runs}) > 1
    seen = 0
    placed = False
    for run in paragraph.runs:
        text = run.text or ""
        if placed:
            run.text = ""
            continue
        if seen + len(text) <= prefix_len:
            seen += len(text)
            continue
        keep = text[: max(0, prefix_len - seen)]
        if mixed_bold and keep:
            import copy

            from docx.text.run import Run

            twin = copy.deepcopy(run._r)
            run._r.addnext(twin)
            run.text = keep
            fresh = Run(twin, paragraph)
            fresh.text = new_text
            fresh.bold = None
        else:
            run.text = keep + new_text
            if mixed_bold:
                run.bold = None
        placed = True
        seen += len(text)
    if not placed:
        paragraph.add_run(new_text)


def _delete_and_renumber(doc, gone: list[int]) -> None:
    rows = []
    for paragraph in doc.paragraphs:
        found = _NUMBER_RE.match(paragraph.text or "")
        if found:
            rows.append((int(found.group(1)), paragraph))
    present = {n for n, _p in rows}
    for n in gone:
        if n not in present:
            raise AmendError(f"paragraph {n} is not in the statement")
    new_number = 0
    for n, paragraph in rows:
        if n in gone:
            if _has_picture(paragraph):
                raise AmendError(f"paragraph {n} holds a picture; remove it by hand")
            paragraph._p.getparent().remove(paragraph._p)
            continue
        new_number += 1
        if new_number == n:
            continue
        for run in paragraph.runs:
            if re.search(r"\d+", run.text or ""):
                run.text = re.sub(r"\d+", str(new_number), run.text, count=1)
                break
        found = _NUMBER_RE.match(paragraph.text or "")
        if not found or int(found.group(1)) != new_number:
            raise AmendError(f"paragraph {n} cannot be renumbered; remove the paragraph by hand")


def apply_to_docx(
    docx_bytes: bytes,
    changes: dict[int, str],
    additions: Iterable[str] = (),
    deletions: Iterable[int] = (),
    sub_changes: dict[tuple[int, str], str] | None = None,
) -> bytes:
    import copy

    from docx import Document
    from docx.text.paragraph import Paragraph

    doc = Document(io.BytesIO(docx_bytes))
    if sub_changes:
        by_key = {(r["para"], r["sub"]): r["index"] for r in lettered_points(docx_bytes)}
        for key, text in sub_changes.items():
            index = by_key.get((int(key[0]), str(key[1]).lower()))
            if index is None:
                raise AmendError(f"lettered point {key[0]}({key[1]}) is not in the statement")
            point = doc.paragraphs[index]
            if _has_picture(point):
                raise AmendError(f"lettered point {key[0]}({key[1]}) holds a picture; change it by hand")
            _set_body_text(point, str(text).strip(), _LETTER_RE)
    numbered = {}
    for paragraph in doc.paragraphs:
        found = _NUMBER_RE.match(paragraph.text or "")
        if found:
            numbered[int(found.group(1))] = paragraph
    for para, text in changes.items():
        if int(para) == 0:
            from documents import ws_cleanup as _wc

            opening = _wc._opening_paragraph(doc)
            if opening is None or _has_picture(opening):
                raise AmendError("the statement's opening line was not found")
            _set_body_text(opening, str(text).strip())
            continue
        paragraph = numbered.get(int(para))
        if paragraph is None:
            raise AmendError(f"paragraph {para} is not in the statement")
        if _has_picture(paragraph):
            raise AmendError(f"paragraph {para} holds a picture; change it by hand")
        _set_body_text(paragraph, str(text).strip())
    extra = [str(t).strip() for t in additions if str(t or "").strip()]
    if extra:
        if not numbered:
            raise AmendError("the statement has no numbered paragraphs to add after")
        last_no = max(numbered)
        last = numbered[last_no]
        anchor = last._p
        for offset, text in enumerate(extra, 1):
            element = copy.deepcopy(last._p)
            for drawing in element.xpath(".//w:drawing | .//w:pict"):
                drawing.getparent().remove(drawing)
            anchor.addnext(element)
            anchor = element
            fresh = Paragraph(element, last._parent)
            found = _NUMBER_RE.match(fresh.text or "")
            number_text = found.group(0) if found else ""
            gap = number_text[len(number_text.rstrip()):] or "\t"
            numeral = re.sub(r"\d+", str(last_no + offset), number_text.strip(), count=1) if number_text else f"{last_no + offset}."
            runs = fresh.runs
            if runs:
                runs[0].text = f"{numeral}{gap}{text}"
                for run in runs[1:]:
                    run.text = ""
            else:
                fresh.add_run(f"{numeral}{gap}{text}")
    gone = sorted({int(n) for n in deletions})
    if gone:
        _delete_and_renumber(doc, gone)
    from documents import ws_cleanup

    ws_cleanup.house_bold(doc)
    buffer = io.BytesIO()
    doc_properties.stamp(doc)
    doc.save(buffer)
    return buffer.getvalue()




def items_prompt(email_text: str, paragraph_count: int) -> str:
    return (
        "JOB: items\n"
        "A client has replied about the draft of their witness statement. Split their email into separate items.\n"
        "For each item give:\n"
        '- "para": the paragraph number the item is about, as a number, or null when the client does not say;\n'
        '- "type": one of "edit" (change words that are there), "addition" (add something new), "removal" (take '
        'something out), "question_to_solicitor" (the client asks us whether something is right or allowed, e.g. "is it '
        'OK to say it ended in October?"), "asks_advice" (the client asks whether something is worth doing, e.g. "is it '
        'worth adding ...?");\n'
        '- "client_words": the client\'s own words for that item, copied exactly from the email.\n'
        "Leave out greetings, thanks and sign-offs. Do not answer anything and do not add anything.\n"
        f"The statement has {paragraph_count} numbered paragraphs.\n"
        'Answer with JSON only: {"items": [{"para": 4, "type": "edit", "client_words": "..."}]}\n\n'
        f"CLIENT EMAIL:\n{email_text.strip()}\n"
    )


_PARA_NAMED = re.compile(r"(?:\bparas?\b|\bparagraphs?\b|\bpoints?\b|\bnos?\b\.?|\bnumber\b|#)\s*((?:\d+\s*(?:,|and|&|-|to)?\s*)+)", re.IGNORECASE)
_LINE_NUMBER = re.compile(r"^\s*(\d+)\s*[.)]", re.MULTILINE)


def named_paragraphs(email_text: str) -> set[int]:
    found = {int(n) for m in _PARA_NAMED.finditer(email_text) for n in re.findall(r"\d+", m.group(1))}
    return found | {int(m.group(1)) for m in _LINE_NUMBER.finditer(email_text)}


def parse_items(email_text: str, paragraph_numbers: Iterable[int], call: CallModel) -> list[dict[str, Any]]:
    numbers = set(int(n) for n in paragraph_numbers)
    try:
        data = _json(_ask(call, JOB_ITEMS, items_prompt(email_text, len(numbers))))
    except Exception as exc:
        raise AmendError(f"the client's email could not be read into items ({type(exc).__name__})") from exc
    rows = data.get("items") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise AmendError("the client's email could not be read into items (no list)")
    items = []
    for n, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        client_words = re.sub(r"\s+", " ", str(row.get("client_words") or "")).strip()
        if not client_words:
            continue
        kind = str(row.get("type") or "").strip().lower()
        para = row.get("para")
        try:
            para = int(para) if para not in (None, "", "null") else None
        except (TypeError, ValueError):
            para = None
        item = {"id": f"i{n}", "para": para, "type": kind, "client_words": client_words, "problem": ""}
        if kind not in ITEM_TYPES:
            item["problem"] = f"the request could not be labelled ({kind or 'no type'})"
        elif share_present(client_words, email_text) < 0.8:
            item["problem"] = "these words are not in the client's email as written"
        elif para is not None and para not in numbers:
            item["problem"] = f"the statement has no paragraph {para}"
        elif para is not None and para not in named_paragraphs(email_text):
            item["para"] = None
        items.append(item)
    return items


def locate(item: dict[str, Any], paragraphs: list[dict[str, Any]]) -> int | None:
    phrases = [q for q in quoted(item["client_words"]) if len(words(q)) >= 2]
    hits = {p["para"] for p in paragraphs for q in phrases if normalise(q) in normalise(p["text"])}
    if len(hits) == 1:
        return hits.pop()
    if hits:
        return None
    scored = []
    for p in paragraphs:
        best = max((similarity(s, item["client_words"]) for s in sentences(p["text"])), default=0.0)
        scored.append((best, p["para"]))
    scored.sort(reverse=True)
    if scored and scored[0][0] >= 0.5 and (len(scored) == 1 or scored[1][0] < scored[0][0] - 0.15):
        return scored[0][1]
    return None


def locate_by_facts(item: dict[str, Any], paragraphs: list[dict[str, Any]], call: CallModel) -> int | None:
    want = content_words(item["client_words"])
    ranked = sorted(((len(want & content_words(p["text"])), -p["para"], p) for p in paragraphs), key=lambda r: (r[0], r[1]), reverse=True)
    pool = [p for shared, _n, p in ranked if shared >= LOCATE_MIN_SHARED][:MAX_LOCATE_ASKS]
    answers = _parallel(lambda p: same_fact(p["para"], p["text"], None, item, call), pool)
    return next((p["para"] for p, yes in zip(pool, answers) if yes), None)




def facts_prompt(text: str) -> str:
    fields = ", ".join(FACT_FIELDS)
    return (
        "JOB: facts\n"
        "Read this text from a witness statement and pull out its facts. Use only what the text says.\n"
        f"Fields: {fields}. residence_claim is any statement of where someone lives or is staying.\n"
        "crime_ref is a police reference number. For each field you fill, give the value and the exact words of the "
        'text it comes from. Leave a field out when the text does not say it.\n'
        'Answer with JSON only: {"date": {"value": "3 March 2025", "quote": "on 3 March 2025"}, ...}\n\n'
        f"TEXT:\n{text.strip()}\n"
    )


def extract_facts(text: str, call: CallModel) -> dict[str, Any]:
    try:
        data = _json(_ask(call, JOB_FACTS, facts_prompt(text)))
    except Exception:
        return {"_unread": True}
    if not isinstance(data, dict):
        return {"_unread": True}
    source = normalise(text)
    out: dict[str, Any] = {}
    for field in FACT_FIELDS:
        entry = data.get(field)
        if isinstance(entry, str):
            entry = {"value": entry, "quote": entry}
        if not isinstance(entry, dict):
            continue
        value = re.sub(r"\s+", " ", str(entry.get("value") or "")).strip()
        quote = re.sub(r"\s+", " ", str(entry.get("quote") or "")).strip()
        if not value:
            continue
        if quote and normalise(quote) in source:
            out[field] = {"value": value, "quote": quote}
        elif normalise(value) in source or share_present(value, text) >= 0.8:
            out[field] = {"value": value, "quote": value}
    return out


def date_key(value: str) -> tuple[int | None, int | None, int | None]:
    text = normalise(value)
    text = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", text).replace(" of ", " ")
    figures = re.search(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b", text)
    if figures:
        day, month, year = (int(g) for g in figures.groups())
        return (year + 2000 if year < 100 else year), month, day
    month = next((n for name, n in _MONTHS.items() if re.search(rf"\b{name}\b", text)), None)
    year_m = re.search(r"\b(19|20)\d{2}\b", text)
    year = int(year_m.group(0)) if year_m else None
    day_m = re.search(r"\b(\d{1,2})\b(?!\d)", re.sub(r"\b(19|20)\d{2}\b", "", text)) if month else None
    return year, month, (int(day_m.group(1)) if day_m else None)


def same_date(a: str, b: str) -> bool:
    ya, ma, da = date_key(a)
    yb, mb, db = date_key(b)
    if ma is None or mb is None or ma != mb:
        return False
    if ya is not None and yb is not None and ya != yb:
        return False
    return da is None or db is None or da == db


def _ref(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", normalise(value))


def _event_words(facts: dict[str, Any]) -> set[str]:
    return content_words(" ".join(str((facts.get(f) or {}).get("value") or "") for f in ("event", "what", "where")))


def ledger(paragraph_facts: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for para, facts in sorted(paragraph_facts.items()):
        for field in FACT_FIELDS:
            entry = facts.get(field)
            if isinstance(entry, dict):
                rows.append({"para": para, "field": field, "value": entry["value"], "quote": entry["quote"]})
    return rows




def related(a: dict[str, Any], b: dict[str, Any]) -> str:
    if not a or not b or a.get("_unread") or b.get("_unread"):
        return ""
    ra, rb = (a.get("crime_ref") or {}).get("value"), (b.get("crime_ref") or {}).get("value")
    if ra and rb and _ref(ra) == _ref(rb):
        return f"the same crime reference ({rb})"
    if a.get("residence_claim") and b.get("residence_claim"):
        return "a claim about where someone lives"
    shared = _event_words(a) & _event_words(b)
    da, db = (a.get("date") or {}).get("value"), (b.get("date") or {}).get("value")
    if len(shared) >= 2:
        return "the same event (" + ", ".join(sorted(shared)[:3]) + ")"
    if shared and da and db and same_date(da, db):
        return f"the same event on the same date ({db})"
    return ""


def candidates(source_para: int | None, item_facts: dict[str, Any], paragraph_facts: dict[int, dict[str, Any]]) -> list[tuple[int, str]]:
    found: dict[int, str] = {}
    source = paragraph_facts.get(source_para, {}) if source_para is not None else {}
    for para, facts in sorted(paragraph_facts.items()):
        if para == source_para:
            continue
        why = related(source, facts) or related(item_facts, facts)
        if why:
            found[para] = why
    return list(found.items())[:MAX_CANDIDATES]




def edit_prompt(paragraph: str, item: dict[str, Any]) -> str:
    action = {
        EDIT: "Make this change the client asked for",
        ADDITION: "Add this, which the client asked to add",
        REMOVAL: "Remove this, which the client asked to take out",
    }.get(item["type"], "Make this change the client asked for")
    return (
        "JOB: edit\n"
        "Here is ONE paragraph of a witness statement, written in the first person by the client.\n"
        f"{action}, and nothing else. Keep every other sentence and word exactly as it is. Do not add opinions, "
        "descriptions or anything the client did not say. Do not use text from any other paragraph.\n"
        "Write the change in the voice of the rest of the paragraph: a plain, dated statement of fact. Never copy "
        "the client's email wording into the paragraph (no \"I can clarify\", \"that's the day\", \"as I said\"), "
        "and never repeat a fact the paragraph already states. Change a date or detail in the sentence that holds "
        "it instead of adding a sentence. If the paragraph already says what the client asks for, or the request "
        "does not apply to this paragraph, return it exactly unchanged.\n"
        "Answer with the whole paragraph only, no number, no quotes, no comment.\n\n"
        f"PARAGRAPH:\n{paragraph.strip()}\n\nTHE CLIENT'S REQUEST:\n{item['client_words']}\n"
    )


def new_paragraph_prompt(item: dict[str, Any]) -> str:
    return (
        "JOB: new_paragraph\n"
        "A client wants this added to their witness statement as a new paragraph. Write it as one paragraph in the "
        "first person, using only what the client says here. Add no opinion, description or fact of your own.\n"
        "Answer with the paragraph only, no number, no quotes, no comment.\n\n"
        f"THE CLIENT'S WORDS:\n{item['client_words']}\n"
    )


def _clean_answer(text: str) -> str:
    text = re.sub(r"^```\w*\s*|\s*```$", "", str(text or "").strip())
    text = re.sub(r"^(?:paragraph|para)\s*\d*\s*[:.-]\s*", "", text, flags=re.I)
    text = strip_number(text)
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    return re.sub(r"\s+", " ", text).strip()


def edit_paragraph(paragraph: str, item: dict[str, Any], call: CallModel) -> str:
    try:
        answer = _clean_answer(_ask(call, JOB_EDIT, edit_prompt(paragraph, item)))
    except Exception as exc:
        raise AmendError(f"the model did not answer ({type(exc).__name__})") from exc
    if not answer:
        raise AmendError("the model's answer was empty")
    if len(answer) > 2 * (len(paragraph) + len(item["client_words"])) + 200:
        raise AmendError("the model's answer was far longer than the paragraph")
    return answer


def new_paragraph(item: dict[str, Any], call: CallModel) -> str:
    try:
        answer = _clean_answer(_ask(call, JOB_NEW, new_paragraph_prompt(item)))
    except Exception as exc:
        raise AmendError(f"the model did not answer ({type(exc).__name__})") from exc
    if not answer:
        raise AmendError("the model's answer was empty")
    return answer




def missing_sentences(before: str, after: str) -> list[str]:
    return [s for s in sentences(before) if share_present(s, after) < KEPT_SHARE]


def added_sentences(before: str, after: str) -> list[str]:
    return [s for s in sentences(after) if share_present(s, before) < KEPT_SHARE]


def merged_from(after: str, before: str, others: dict[int, str]) -> list[tuple[int, str]]:
    out = []
    for sentence in added_sentences(before, after):
        if len(words(sentence)) < 5:
            continue
        for para, text in others.items():
            if share_present(sentence, text) >= MERGED_SHARE:
                out.append((para, sentence))
                break
    return out




def same_fact_prompt(para: int, para_text: str, source_para: int | None, item: dict[str, Any]) -> str:
    where = f"paragraph {source_para}" if source_para is not None else "the statement"
    return (
        "JOB: same_fact\n"
        f"Paragraph {para} of a witness statement says: \"{para_text.strip()}\"\n"
        f"The client's correction to {where} says: \"{item['client_words']}\"\n"
        f"Does the correction change something paragraph {para} also states (the same event, date, person, place or "
        "reference)? Answer yes only if it does.\n"
        'Answer with JSON only: {"same": true or false, "corrected_sentence": "the sentence of the paragraph as it '
        'should read, or empty"}\n'
    )


def same_fact(para: int, para_text: str, source_para: int | None, item: dict[str, Any], call: CallModel) -> bool | None:
    try:
        data = _json(_ask(call, JOB_SAME, same_fact_prompt(para, para_text, source_para, item)))
    except Exception:
        return None
    value = data.get("same") if isinstance(data, dict) else None
    if isinstance(value, str):
        value = value.strip().lower() in ("yes", "true")
    return bool(value) if value is not None else None




def editorial_words(before: str, after: str, client_words: str) -> list[str]:
    theirs = normalise(client_words)
    added = normalise(" ".join(added_sentences(before, after))) if before else normalise(after)
    if before:
        old = set(words(before))
        added += " " + " ".join(w for w in words(after) if w not in old)
    hits = []
    for phrase in EDITORIAL_PHRASES:
        if re.search(rf"\b{re.escape(phrase)}\b", added) and not re.search(rf"\b{re.escape(phrase)}\b", theirs):
            hits.append(phrase)
    for word in EDITORIAL_WORDS:
        if re.search(rf"\b{word}\b", added) and not re.search(rf"\b{word}\b", theirs) and not re.search(rf"\b{word}\b", normalise(before)):
            hits.append(word)
    return hits



DB_FIELDS = {
    "date": "a key date (matter chronology)",
    "who": "a name (people / matter parties)",
    "where": "an address (people / matter parties)",
    "residence_claim": "the respondent's address (matter parties)",
}
_DOB_RE = re.compile(r"\b(?:born|date of birth|d\.o\.b|dob)\b", re.I)


def db_updates(para: int | None, item: dict[str, Any], before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for fact, field in DB_FIELDS.items():
        old = (before.get(fact) or {}).get("value") if isinstance(before.get(fact), dict) else ""
        new = (after.get(fact) or {}).get("value") if isinstance(after.get(fact), dict) else ""
        if not new or not old or normalise(old) == normalise(new):
            continue
        if fact == "date" and _DOB_RE.search(item["client_words"]):
            field = "the date of birth (people)"
        out.append({"field": field, "current": old, "proposed": new, "para": para, "quote": (after.get(fact) or {}).get("quote") or new})
    return out




def target_in_text(client_words: str, text: str) -> bool:
    phrases = quoted(client_words)
    if phrases:
        return normalise(phrases[-1]) in normalise(text)
    mine = content_words(client_words)
    return bool(mine) and len(mine & content_words(text)) / len(mine) >= 0.7


def repeats(items: list[dict[str, Any]], earlier: list[dict[str, Any]], current: dict[int, str]) -> list[dict[str, Any]]:
    out = []
    for item in items:
        if item["type"] not in ACTIONABLE or item.get("problem"):
            continue
        for past in earlier:
            hit = None
            for old in past.get("items") or []:
                if old.get("type") not in ACTIONABLE:
                    continue
                score = similarity(item["client_words"], old.get("client_words", ""))
                same_para = item["para"] is not None and item["para"] == old.get("placed", old.get("para"))
                if (same_para and score >= 0.35) or score >= 0.6:
                    hit = old
                    break
            if hit:
                para = item["para"] if item["para"] is not None else hit.get("placed", hit.get("para"))
                text = current.get(para, "") if para is not None else ""
                out.append({
                    "item": item["id"], "para": para, "client_words": item["client_words"],
                    "earlier_round": int(past.get("round") or 0), "in_text_now": bool(text) and target_in_text(hit.get("client_words", ""), text),
                })
                break
    return out


def changed_counts(earlier: list[dict[str, Any]]) -> dict[int, int]:
    counts: dict[int, int] = {}
    for past in earlier:
        for para in set(past.get("changed") or []):
            counts[int(para)] = counts.get(int(para), 0) + 1
    return counts




def _parallel(func, args: list, workers: int = MAX_WORKERS) -> list:
    if not args:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(args)))) as pool:
        return list(pool.map(func, args))


DESIGN_PIPELINE = "pipeline"
DESIGN_POINTMAN = "point_man"
DESIGN = DESIGN_POINTMAN


def prepare_review(
    paragraphs: list[dict[str, Any]],
    email_text: str,
    call: CallModel,
    *,
    earlier: list[dict[str, Any]] | None = None,
    round_no: int = 1,
    design: str | None = None,
) -> dict[str, Any]:
    design = design or DESIGN
    if design != DESIGN_PIPELINE:
        return prepare_review_pointman(paragraphs, email_text, call, earlier=earlier, round_no=round_no)
    return _prepare_review_pipeline(paragraphs, email_text, call, earlier=earlier, round_no=round_no)


DESIGN_BOARD = "board"


_NAME_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’-]*")


def detect_renames(changes: Iterable[dict[str, Any]], known: Iterable[str]) -> dict[str, str]:
    import difflib

    keys = {w.lower() for name in known for w in _NAME_WORD_RE.findall(str(name or "")) if len(w) > 2}
    out: dict[str, str] = {}
    for change in changes:
        before = _NAME_WORD_RE.findall(str(change.get("before") or ""))
        after = _NAME_WORD_RE.findall(str(change.get("after") or ""))
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, [w.lower() for w in before], [w.lower() for w in after], autojunk=False).get_opcodes():
            if tag != "replace" or i2 - i1 != j2 - j1:
                continue
            for old, new in zip(before[i1:i2], after[j1:j2]):
                if old.lower() in keys and old[:1].isupper() and new[:1].isupper() and _edit_distance(old.lower(), new.lower()) <= min(3, len(old) // 3):
                    out[old.title()] = new.title()
    return out


def _edit_distance(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        row = [i]
        for j, cb in enumerate(b, 1):
            row.append(min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = row
    return previous[-1]


def rename_everywhere(docx_bytes: bytes, renames: dict[str, str]) -> tuple[bytes, int]:
    from docx import Document

    from onboarding.pipeline import amend_proofread

    if not renames:
        return docx_bytes, 0
    pattern = re.compile(r"(?<![A-Za-z])(" + "|".join(re.escape(o) for o in sorted(renames, key=len, reverse=True)) + r")(?![A-Za-z])", re.I)
    lookup = {o.lower(): n for o, n in renames.items()}

    def paragraphs_of(container):
        yield from container.paragraphs
        for table in container.tables:
            for row in table.rows:
                for cell in row.cells:
                    yield from paragraphs_of(cell)

    doc = Document(io.BytesIO(docx_bytes))
    containers = [doc, *[part for s in doc.sections for part in (s.header, s.footer)]]
    made = 0
    for container in containers:
        for paragraph in paragraphs_of(container):
            for match in reversed(list(pattern.finditer(paragraph.text))):
                word, new = match.group(1), lookup[match.group(1).lower()]
                new = new.upper() if word.isupper() else new.lower() if word.islower() else new
                if amend_proofread.replace_in_paragraph(paragraph, match.start(), match.end(), new):
                    made += 1
    out = io.BytesIO()
    doc_properties.stamp(doc)
    doc.save(out)
    return out.getvalue(), made


def review_from_board(
    paragraphs: list[dict[str, Any]],
    payload: dict[str, Any],
    *,
    round_no: int = 1,
    opening: str = "",
    known_names: Iterable[str] = (),
    lettered: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    text_of = {p["para"]: p["text"] for p in paragraphs}
    if opening:
        text_of = {0: opening, **text_of}
    out: list[dict[str, Any]] = []
    unplaced: list[dict[str, Any]] = []
    sub_text = {(r["para"], r["sub"]): r["text"] for r in lettered or []}
    for change in payload.get("paragraphs") or []:
        para, before, after = change.get("para"), str(change.get("before") or ""), change.get("after")
        words = "" if after is None else join_breaks(after)
        key = sub_key(para)
        if key is not None:
            label = f"{key[0]}({key[1]})"
            if key not in sub_text:
                unplaced.append({"type": "client_edit", "client_words": words, "why": f"lettered point {label} is not in the statement"})
            elif after is None:
                unplaced.append({"type": "client_edit", "client_words": words, "why": f"lettered point {label}: a lettered point cannot be removed automatically"})
            elif normalise(sub_text[key]) != normalise(before):
                unplaced.append({"type": "client_edit", "client_words": words, "why": f"lettered point {label} has changed since the client's page was made"})
            elif words:
                out.append({
                    "id": f"p{key[0]}{key[1]}", "para": key[0], "sub": key[1], "label": label, "before": sub_text[key], "after": words,
                    "why": "The client's own edit on the amendment page.", "client_words": words, "flags": [],
                })
            else:
                unplaced.append({"type": "client_edit", "client_words": words, "why": f"lettered point {label} was left empty: a lettered point cannot be removed automatically"})
            continue
        if isinstance(para, bool) or not isinstance(para, int):
            unplaced.append({"type": "client_edit", "client_words": words, "why": f"paragraph {para}: a lettered point cannot be placed in the statement automatically"})
            continue
        if para not in text_of:
            unplaced.append({"type": "client_edit", "client_words": words, "why": f"paragraph {para} is not in the statement"})
            continue
        if normalise(text_of[para]) != normalise(before):
            unplaced.append({"type": "client_edit", "client_words": words, "why": f"paragraph {para} has changed since the client's page was made"})
            continue
        item: dict[str, Any] = {
            "id": f"p{para}", "para": para, "before": text_of[para], "after": words,
            "why": "The client's own edit on the amendment page.", "client_words": words, "flags": [],
        }
        if after is None:
            item["delete"] = True
        out.append(item)
    notes = [f"Detail {d.get('label')}: {d.get('before')} became {d.get('after')} on the client's page. Update the Client tab if it is right." for d in payload.get("details") or []]
    return {
        "round": round_no,
        "design": DESIGN_BOARD,
        "items": [],
        "paragraphs": sorted(out, key=lambda i: (i["para"], i.get("sub") or "")),
        "questions": [],
        "unplaced": unplaced,
        "db_updates": [],
        "repeats": [],
        "notes": notes,
        "facts": {},
        "item_facts": {},
        "checks": [],
        "touched": sorted({i["para"] for i in out}),
        "before": {str(p["para"]): p["text"] for p in paragraphs},
        "before_sub": {f"{k[0]}({k[1]})": t for k, t in sub_text.items()},
        "renames": detect_renames(out, known_names),
    }


def _flags_for(para: int, before: str, after: str, client_words: str, *, removal: bool, text_of: dict[int, str]) -> list[dict[str, Any]]:
    flags = []
    missing = missing_sentences(before, after)
    if missing:
        flags.append({"kind": FLAG_REVIEW, "text": "Not in the new text: " + " | ".join(missing)})
    if removal and not missing:
        flags.append({"kind": FLAG_REVIEW, "text": "The client asked for a removal: confirm it."})
    for other, sentence in merged_from(after, before, {n: t for n, t in text_of.items() if n != para}):
        flags.append({"kind": FLAG_MERGED, "text": f"Text from paragraph {other}: {sentence}"})
    editorial = editorial_words(before, after, client_words)
    if editorial:
        flags.append({"kind": FLAG_EDITORIAL, "text": "Characterises rather than states a fact: " + ", ".join(editorial)})
    return flags


def question_leaks(before: str, after: str, questions: list[dict[str, Any]], actionable: list[dict[str, Any]]) -> list[str]:
    introduced = content_words(after) - content_words(before)
    if not introduced:
        return []
    own: set[str] = set()
    for item in actionable:
        own |= content_words(str(item.get("client_words") or ""))
    present = content_words(before)
    leaked: set[str] = set()
    for question in questions:
        leaked |= introduced & (content_words(str(question.get("client_words") or "")) - own - present)
    return sorted(leaked)


def prepare_review_pointman(
    paragraphs: list[dict[str, Any]],
    email_text: str,
    call: CallModel,
    *,
    earlier: list[dict[str, Any]] | None = None,
    round_no: int = 1,
) -> dict[str, Any]:
    from onboarding.pipeline import amend_pointman

    earlier = list(earlier or [])
    text_of = {p["para"]: p["text"] for p in paragraphs}
    items = parse_items(email_text, text_of, call)
    questions = [{"para": i["para"], "type": i["type"], "client_words": i["client_words"]} for i in items if i["type"] in (QUESTION, ADVICE) and not i["problem"]]
    unplaced = [{"type": i["type"], "client_words": i["client_words"], "why": i["problem"]} for i in items if i["problem"]]
    actionable = [i for i in items if i["type"] in ACTIONABLE and not i["problem"]]
    notes: list[str] = []
    if not actionable:
        result = {"changes": [], "deletions": [], "new_paragraphs": [], "failed": [], "log": [], "dropped": []}
    else:
        result = amend_pointman.run(paragraphs, email_text, actionable, call, [str(q['client_words']) for q in questions])
    notes += result.get("dropped") or []
    changed = {c["para"]: c for c in result["changes"]}
    deleted = {d["para"]: d for d in result.get("deletions") or []}
    for para in sorted(changed):
        leaks = question_leaks(text_of[para], changed[para]["new_text"], questions, actionable)
        if leaks:
            unplaced.append({"type": "question", "client_words": changed[para]["client_words"], "why": f"paragraph {para}: the new text used {', '.join(leaks)} from a question the client asked us, which is not a fact; left as written"})
            del changed[para]
    for f in result["failed"]:
        unplaced.append({"type": "failed", "client_words": f.get("client_words") or "", "why": f"paragraph {f['para']}: {f['issue']}"})
    removals = [i for i in actionable if i["type"] == REMOVAL]
    often = changed_counts(earlier)
    rep = repeats(items, earlier, text_of)
    out_paragraphs: list[dict[str, Any]] = []
    for para, change in sorted(deleted.items()):
        flags = [{"kind": FLAG_REVIEW, "text": "The paragraph is removed and the later ones renumbered: check any reference to a paragraph number."}]
        out_paragraphs.append({
            "id": f"p{para}", "para": para, "before": text_of[para], "after": "", "delete": True,
            "why": ("The client's email: " + "; ".join(change["facts"]) + ".") if change["facts"] else "The client's email.",
            "client_words": change["client_words"], "flags": flags,
        })
    for para, change in sorted(changed.items()):
        before, after = text_of[para], change["new_text"]
        client_words = change["client_words"]
        removal = any(i["para"] == para or (i["para"] is None and similarity(i["client_words"], client_words) >= 0.35) for i in removals)
        flags = _flags_for(para, before, after, email_text, removal=removal, text_of=text_of)
        if client_words and share_present(client_words, email_text) < 0.8:
            flags.append({"kind": FLAG_REVIEW, "text": "The words given as the client's are not in the email as written: check the change against the email."})
        for r in rep:
            words_hit = similarity(r["client_words"], client_words) >= 0.35 if client_words else False
            if r["para"] == para or (r["para"] is None and words_hit):
                state = "the words asked for are already in the text" if r["in_text_now"] else "the earlier change was NOT applied"
                flags.append({"kind": FLAG_ASKED_AGAIN, "text": f"Asked again: first asked in round {r['earlier_round']}; {state}."})
        if often.get(para, 0) + 1 >= OFTEN_ROUNDS:
            flags.append({"kind": FLAG_OFTEN, "text": f"Changed in {often.get(para, 0) + 1} rounds."})
        why = "The client's email: " + "; ".join(change["facts"]) + "." if change["facts"] else "The client's email."
        out_paragraphs.append({"id": f"p{para}", "para": para, "before": before, "after": after, "why": why, "client_words": client_words, "flags": flags})
    db: list[dict[str, Any]] = []
    changed_rows = [p for p in out_paragraphs if p["para"] is not None and not p.get("delete")]
    facts_before = _parallel(lambda p: extract_facts(p["before"], call), changed_rows)
    facts_after = _parallel(lambda p: extract_facts(p["after"], call), changed_rows)
    para_facts: dict[int, dict[str, Any]] = {}
    for p, fb, fa in zip(changed_rows, facts_before, facts_after):
        para_facts[p["para"]] = fb
        if fb.get("_unread") or fa.get("_unread"):
            p["flags"].append({"kind": FLAG_FACTS, "text": "This paragraph's facts could not be read."})
        for update in db_updates(p["para"], {"client_words": p["client_words"]}, fb, fa):
            key = (update["field"], normalise(update["current"]), normalise(update["proposed"]))
            if all((u["field"], normalise(u["current"]), normalise(u["proposed"])) != key for u in db):
                db.append(update)
    for n, new in enumerate(result["new_paragraphs"], 1):
        flags = [{"kind": FLAG_REVIEW, "text": "A new paragraph: check every word against the client's email."}]
        editorial = editorial_words("", new["text"], email_text)
        if editorial:
            flags.append({"kind": FLAG_EDITORIAL, "text": "Characterises rather than states a fact: " + ", ".join(editorial)})
        out_paragraphs.append({"id": f"new{n}", "para": None, "before": "", "after": new["text"], "why": "The client asked to add this.", "client_words": new["client_words"], "flags": flags})
    touched = sorted(set(changed) | set(deleted) | {f["para"] for f in result["failed"]})
    return {
        "round": round_no,
        "design": DESIGN_POINTMAN,
        "items": [{**i, "placed": i["para"]} for i in items],
        "paragraphs": out_paragraphs,
        "questions": questions,
        "unplaced": unplaced,
        "db_updates": db,
        "repeats": [{k: v for k, v in r.items() if k != "item"} for r in rep],
        "notes": notes,
        "facts": {str(k): v for k, v in para_facts.items()},
        "item_facts": {},
        "checks": result["log"],
        "touched": touched,
        "before": {str(p["para"]): p["text"] for p in paragraphs},
    }


def _prepare_review_pipeline(
    paragraphs: list[dict[str, Any]],
    email_text: str,
    call: CallModel,
    *,
    earlier: list[dict[str, Any]] | None = None,
    round_no: int = 1,
) -> dict[str, Any]:
    earlier = list(earlier or [])
    text_of = {p["para"]: p["text"] for p in paragraphs}
    items = parse_items(email_text, text_of, call)
    notes: list[str] = []
    unplaced: list[dict[str, Any]] = []
    questions = [{"para": i["para"], "type": i["type"], "client_words": i["client_words"]} for i in items if i["type"] in (QUESTION, ADVICE) and not i["problem"]]
    for item in items:
        if item["problem"]:
            unplaced.append({"type": item["type"], "client_words": item["client_words"], "why": item["problem"]})
    labels = [dict(i) for i in items]
    actionable = [i for i in items if i["type"] in ACTIONABLE and not i["problem"]]
    for item in actionable:
        if item["para"] is None and item["type"] in (EDIT, REMOVAL):
            item["para"] = locate(item, paragraphs)
            how = "because the words match"
            if item["para"] is None:
                item["para"] = locate_by_facts(item, paragraphs, call)
                how = "because a yes/no check says it is about the same fact: check it"
            if item["para"] is None:
                unplaced.append({"type": item["type"], "client_words": item["client_words"], "why": "the paragraph it is about could not be found; place it by hand"})
            else:
                notes.append(f"The client did not number one request; it was placed on paragraph {item['para']} {how}.")
    placed = [i for i in actionable if i["para"] is not None]
    new_items = [i for i in actionable if i["para"] is None and i["type"] == ADDITION]

    para_numbers = [p["para"] for p in paragraphs]
    para_facts = dict(zip(para_numbers, _parallel(lambda n: extract_facts(text_of[n], call), para_numbers)))
    item_facts = dict(zip([i["id"] for i in placed], _parallel(lambda i: extract_facts(i["client_words"], call), placed)))
    unread = sorted(n for n, f in para_facts.items() if f.get("_unread"))
    if unread:
        notes.append("The facts of paragraph(s) " + ", ".join(map(str, unread)) + " could not be read, so other paragraphs stating the same thing may be missed: check them by hand.")

    work: dict[int, list[tuple[dict[str, Any], str]]] = {}
    for item in placed:
        work.setdefault(item["para"], []).append((item, f"The client asked for this (paragraph {item['para']})."))
    asks = []
    for item in placed:
        if item["type"] == ADDITION:
            continue
        for para, why in candidates(item["para"], item_facts.get(item["id"], {}), para_facts):
            asks.append((item, para, why))
    answers = _parallel(lambda a: same_fact(a[1], text_of[a[1]], a[0]["para"], a[0], call), asks)
    for (item, para, why), answer in zip(asks, answers):
        if answer:
            work.setdefault(para, []).append((item, f"Same fact as paragraph {item['para']} ({why}): confirmed by a yes/no check."))
        elif answer is None:
            notes.append(f"Paragraph {para} may state the same thing as the change to paragraph {item['para']} ({why}), and the check could not be read: look at it.")

    def run_paragraph(para: int) -> dict[str, Any]:
        text, errors = text_of[para], []
        for item, _why in work[para]:
            try:
                text = edit_paragraph(text, item, call)
            except AmendError as exc:
                errors.append((item, str(exc)))
        return {"text": text, "errors": errors}

    touched = sorted(work)
    edited = dict(zip(touched, _parallel(run_paragraph, touched)))
    often = changed_counts(earlier)
    rep = repeats(items, earlier, text_of)
    rep_by_item = {r["item"]: r for r in rep}
    out_paragraphs: list[dict[str, Any]] = []
    db: list[dict[str, Any]] = []
    for para in touched:
        before, after = text_of[para], edited[para]["text"]
        reasons = work[para]
        for item, error in edited[para]["errors"]:
            unplaced.append({"type": item["type"], "client_words": item["client_words"], "why": f"paragraph {para}: the change could not be made ({error}); do it by hand"})
        if normalise(after) == normalise(before):
            if any(why.startswith("Same fact") for _i, why in reasons) and not any(why.startswith("The client") for _i, why in reasons):
                notes.append(f"Paragraph {para} was checked against the correction and needs no change.")
            elif not edited[para]["errors"]:
                unplaced.append({"type": reasons[0][0]["type"], "client_words": reasons[0][0]["client_words"], "why": f"paragraph {para} came back unchanged; make the change by hand if it is needed"})
            continue
        client_words = " / ".join(dict.fromkeys(i["client_words"] for i, _w in reasons))
        flags = []
        missing = missing_sentences(before, after)
        if missing:
            flags.append({"kind": FLAG_REVIEW, "text": "Not in the new text: " + " | ".join(missing)})
        if any(i["type"] == REMOVAL for i, _w in reasons) and not missing:
            flags.append({"kind": FLAG_REVIEW, "text": "The client asked for a removal: confirm it."})
        for other, sentence in merged_from(after, before, {n: t for n, t in text_of.items() if n != para}):
            flags.append({"kind": FLAG_MERGED, "text": f"Text from paragraph {other}: {sentence}"})
        editorial = editorial_words(before, after, client_words)
        if editorial:
            flags.append({"kind": FLAG_EDITORIAL, "text": "Characterises rather than states a fact: " + ", ".join(editorial)})
        for item, _w in reasons:
            r = rep_by_item.get(item["id"])
            if r and (r["para"] == para or r["para"] is None):
                state = "the words asked for are already in the text" if r["in_text_now"] else "the earlier change was NOT applied"
                flags.append({"kind": FLAG_ASKED_AGAIN, "text": f"Asked again: first asked in round {r['earlier_round']}; {state}."})
        if often.get(para, 0) + 1 >= OFTEN_ROUNDS:
            flags.append({"kind": FLAG_OFTEN, "text": f"Changed in {often.get(para, 0) + 1} rounds."})
        if para_facts.get(para, {}).get("_unread"):
            flags.append({"kind": FLAG_FACTS, "text": "This paragraph's facts could not be read."})
        out_paragraphs.append({
            "id": f"p{para}", "para": para, "before": before, "after": after,
            "why": " ".join(dict.fromkeys(w for _i, w in reasons)), "client_words": client_words, "flags": flags,
        })
    changed = [p for p in out_paragraphs if p["para"] is not None]
    for p, facts in zip(changed, _parallel(lambda p: extract_facts(p["after"], call), changed)):
        for update in db_updates(p["para"], {"client_words": p["client_words"]}, para_facts.get(p["para"], {}), facts):
            key = (update["field"], normalise(update["current"]), normalise(update["proposed"]))
            if all((u["field"], normalise(u["current"]), normalise(u["proposed"])) != key for u in db):
                db.append(update)
    for n, item in enumerate(new_items, 1):
        try:
            text = new_paragraph(item, call)
        except AmendError as exc:
            unplaced.append({"type": ADDITION, "client_words": item["client_words"], "why": f"the new paragraph could not be written ({exc}); add it by hand"})
            continue
        flags = [{"kind": FLAG_REVIEW, "text": "A new paragraph: check every word against the client's email."}]
        editorial = editorial_words("", text, item["client_words"])
        if editorial:
            flags.append({"kind": FLAG_EDITORIAL, "text": "Characterises rather than states a fact: " + ", ".join(editorial)})
        out_paragraphs.append({"id": f"new{n}", "para": None, "before": "", "after": text, "why": "The client asked to add this.", "client_words": item["client_words"], "flags": flags})
    return {
        "round": round_no,
        "items": [{**i, "para": labels[n]["para"], "placed": i["para"]} for n, i in enumerate(items)],
        "paragraphs": out_paragraphs,
        "questions": questions,
        "unplaced": unplaced,
        "db_updates": db,
        "repeats": [{k: v for k, v in r.items() if k != "item"} for r in rep],
        "notes": notes,
        "facts": {str(k): v for k, v in para_facts.items()},
        "item_facts": item_facts,
        "touched": touched,
        "before": {str(p["para"]): p["text"] for p in paragraphs},
    }
