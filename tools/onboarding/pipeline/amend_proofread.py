from __future__ import annotations

import io
import re
import sys
from pathlib import Path
from typing import Any, Callable, Iterable
from documents import doc_properties

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

_MID_SENTENCE_CAPITAL_RE = re.compile(r"(?<=[a-z,;:)] )([A-Z][A-Za-z'’-]{2,})")


def protected_names(texts: Iterable[str], record_names: Iterable[str] = ()) -> list[str]:
    out: list[str] = []
    for name in record_names:
        name = " ".join(str(name or "").split())
        if name:
            out.append(name)
            out += [part for part in name.split() if len(part) >= 2]
    for text in texts:
        out += [m.group(1).strip("'’-") for m in _MID_SENTENCE_CAPITAL_RE.finditer(text)]
    seen: set[str] = set()
    return [n for n in out if n and not (n.lower() in seen or seen.add(n.lower()))]


def replace_in_paragraph(paragraph, start: int, end: int, replacement: str) -> bool:
    runs = paragraph.runs
    pos = 0
    done = False
    for run in runs:
        text = run.text
        run_start, run_end = pos, pos + len(text)
        pos = run_end
        if start == end:
            if run_start <= start <= run_end:
                run.text = text[: start - run_start] + replacement + text[start - run_start :]
                return True
            continue
        lo, hi = max(start, run_start), min(end, run_end)
        if hi <= lo:
            continue
        a, b = lo - run_start, hi - run_start
        if not done:
            run.text = text[:a] + replacement + text[b:]
            done = True
        else:
            run.text = text[:a] + text[b:]
    return done


def _name_pairs(db_updates: Iterable[dict[str, Any]]) -> list[tuple[str, str]]:
    from documents import spelling_autofix

    pairs: list[tuple[str, str]] = []
    for update in db_updates:
        if not str(update.get("field") or "").lower().startswith("a name"):
            continue
        old_words, new_words = str(update.get("current") or "").split(), str(update.get("proposed") or "").split()
        if len(old_words) != len(new_words):
            continue
        for old, new in zip(old_words, new_words):
            if old != new and old.isalpha() and new.isalpha() and len(old) >= 3 and spelling_autofix.osa_distance(old.lower(), new.lower()) <= 3 and (old, new) not in pairs:
                pairs.append((old, new))
    return pairs


def respell_names(data: bytes, db_updates: Iterable[dict[str, Any]]) -> tuple[bytes, dict[str, Any]]:
    from docx import Document

    pairs = _name_pairs(db_updates)
    if not pairs:
        return data, {"pairs": [], "replaced": 0}
    doc = Document(io.BytesIO(data))
    containers = [doc]
    for section in doc.sections:
        containers += [section.header, section.footer]
    paragraphs = []
    for container in containers:
        paragraphs += list(container.paragraphs)
        for table in getattr(container, "tables", []):
            for row in table.rows:
                for cell in row.cells:
                    paragraphs += list(cell.paragraphs)
    replaced = 0
    for old, new in pairs:
        for form_old, form_new in {(old, new), (old.upper(), new.upper())}:
            pattern = re.compile(rf"(?<![A-Za-z]){re.escape(form_old)}(?![A-Za-z])")
            for paragraph in paragraphs:
                for match in reversed(list(pattern.finditer(paragraph.text))):
                    if replace_in_paragraph(paragraph, match.start(), match.end(), form_new):
                        replaced += 1
    out = io.BytesIO()
    doc_properties.stamp(doc)
    doc.save(out)
    return out.getvalue(), {"pairs": [{"from": o, "to": n} for o, n in pairs], "replaced": replaced}


def _plain(paragraph) -> bool:
    return "".join(run.text for run in paragraph.runs) == paragraph.text


def _unchanged_from(paragraphs: list[Any], earlier: bytes) -> set[int]:
    from docx import Document

    left: dict[str, int] = {}
    for p in Document(io.BytesIO(earlier)).paragraphs:
        left[p.text] = left.get(p.text, 0) + 1
    same: set[int] = set()
    for i, p in enumerate(paragraphs):
        if left.get(p.text, 0) > 0:
            left[p.text] -= 1
            same.add(i)
    return same


def proofread_docx(
    data: bytes, record_names: Iterable[str] = (), *, runner: Callable | None = None, second: Callable | None = None, only_changed_from: bytes | None = None
) -> tuple[bytes, dict[str, Any]]:
    from docx import Document

    from documents import model_proofread

    doc = Document(io.BytesIO(data))
    paragraphs = doc.paragraphs
    same = _unchanged_from(paragraphs, only_changed_from) if only_changed_from is not None else set()
    texts = ["" if i in same else (p.text if _plain(p) else "") for i, p in enumerate(paragraphs)]
    result = model_proofread.proofread(texts, protected=protected_names(texts, record_names), runner=runner, second=second)
    applied = [e for e in result.edits if e.applied]
    for edit in sorted(applied, key=lambda e: (e.para, e.start), reverse=True):
        replace_in_paragraph(paragraphs[edit.para], edit.start, edit.end, edit.replacement)
    out = io.BytesIO()
    doc.save(out)
    kept = [e for e in result.edits if not e.applied]
    report = {
        "checked": bool(result.checked),
        "skipped": sum(1 for i in same if paragraphs[i].text.strip()),
        "failures": int(result.failures),
        "corrections": [{"para": e.label, "from": e.before or e.original, "to": e.after or e.replacement} for e in applied],
        "kept": [{"para": e.label, "text": e.before or e.original, "why": e.reason} for e in kept],
    }
    return out.getvalue(), report
