#!/usr/bin/env python3
"Replace text in a Word file the way a person would: across runs, keeping the formatting, with a diff (gh#2535)."
from __future__ import annotations

import argparse
import difflib
import sys
from dataclasses import dataclass
from pathlib import Path

from docx import Document


@dataclass
class Change:
    where: str
    before: str
    after: str


def _table_paragraphs(table, where: str):
    for r, row in enumerate(table.rows, 1):
        seen: set = set()
        for c, cell in enumerate(row.cells, 1):
            if cell._tc in seen:
                continue
            seen.add(cell._tc)
            here = f"{where} row {r} cell {c}"
            for paragraph in cell.paragraphs:
                yield here, paragraph
            for inner in cell.tables:
                yield from _table_paragraphs(inner, here + " table")


def iter_paragraphs(doc):
    "``(where, paragraph)`` for the body, its tables, and every section's headers and footers, each once."
    done: set = set()

    def fresh(items):
        for where, paragraph in items:
            if paragraph._p not in done:
                done.add(paragraph._p)
                yield where, paragraph

    yield from fresh(("body", p) for p in doc.paragraphs)
    for t, table in enumerate(doc.tables, 1):
        yield from fresh(_table_paragraphs(table, f"table {t}"))
    for s, section in enumerate(doc.sections, 1):
        for name in ("header", "first_page_header", "even_page_header", "footer", "first_page_footer", "even_page_footer"):
            part = getattr(section, name)
            if part.is_linked_to_previous:
                continue
            yield from fresh((f"section {s} {name}", p) for p in part.paragraphs)
            for t, table in enumerate(part.tables, 1):
                yield from fresh(_table_paragraphs(table, f"section {s} {name} table {t}"))


def replace_in_runs(runs, old: str, new: str) -> int:
    "Replace every ``old`` in the runs' joined text with ``new``, keeping each run's formatting. Returns the count."
    if not old:
        raise ValueError("the text to replace is empty")
    count = 0
    searched = 0
    while True:
        texts = [r.text for r in runs]
        start = "".join(texts).find(old, searched)
        if start == -1:
            return count
        end = start + len(old)
        cursor = 0
        touched = []
        for idx, text in enumerate(texts):
            if text and cursor < end and cursor + len(text) > start:
                touched.append((idx, cursor))
            cursor += len(text)
        first, first_at = touched[0]
        last, last_at = touched[-1]
        prefix = texts[first][: start - first_at]
        suffix = texts[last][end - last_at:]
        runs[first].text = prefix + new + (suffix if last == first else "")
        for idx, _ in touched[1:]:
            runs[idx].text = suffix if idx == last else ""
        count += 1
        searched = start + len(new)


def edit_document(doc, pairs: list[tuple[str, str]]) -> list[Change]:
    "Apply each ``(old, new)`` in order to ``doc``; the list says every paragraph that changed."
    changes: list[Change] = []
    for where, paragraph in iter_paragraphs(doc):
        before = paragraph.text
        for old, new in pairs:
            replace_in_runs(paragraph.runs, old, new)
        if paragraph.text != before:
            changes.append(Change(where, before, paragraph.text))
    return changes


def render_diff(changes: list[Change]) -> str:
    out = []
    for change in changes:
        out.append(f"@@ {change.where}")
        out.extend(difflib.unified_diff([change.before], [change.after], "before", "after", lineterm="", n=0))
    return "\n".join(line for line in out if not line.startswith(("---", "+++", "@@ -")))


def edit_file(source: Path, pairs: list[tuple[str, str]], destination: Path | None = None) -> list[Change]:
    "Edit ``source`` and save to ``destination`` (``None`` writes nothing: a dry run). Returns the changes."
    doc = Document(str(source))
    changes = edit_document(doc, pairs)
    if destination is not None and changes:
        doc.save(str(destination))
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", type=Path, help="the .docx to edit")
    parser.add_argument("--replace", nargs=2, action="append", metavar=("OLD", "NEW"), required=True)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--out", type=Path, help="save to this file, leaving the original alone")
    target.add_argument("--in-place", action="store_true", help="save over the original")
    target.add_argument("--dry-run", action="store_true", help="print the diff, write nothing (the default without --out)")
    args = parser.parse_args(argv)
    destination = args.out or (args.path if args.in_place else None)
    changes = edit_file(args.path, [tuple(p) for p in args.replace], destination)
    if not changes:
        print("Nothing matched: no change made.", file=sys.stderr)
        return 1
    print(render_diff(changes))
    print(f"{len(changes)} paragraph(s) changed; " + (f"saved to {destination}" if destination else "nothing written (dry run)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
