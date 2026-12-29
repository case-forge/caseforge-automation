
from __future__ import annotations

import difflib
import html
import re
from typing import Any

FONT = "font-family: Arial, sans-serif; font-size: 12pt;"
DELETED = "color: #c82613; text-decoration: line-through;"
INSERTED = "color: #0c882a; background-color: #e6f4ea; text-decoration: underline;"
INTRO = (
    "Below is exactly what we changed. Words we took out are "
    f'<span style="{DELETED}">red and struck through</span>; words we added are '
    f'<span style="{INSERTED}">green and underlined</span>. Everything else is as you wrote it.'
)
_TOKEN = re.compile(r"\s+|\S+")


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def word_diff(before: str, after: str) -> list[tuple[str, str]]:
    a, b = _TOKEN.findall(before or ""), _TOKEN.findall(after or "")
    parts: list[tuple[str, str]] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            parts.append(("same", "".join(a[i1:i2])))
            continue
        if i2 > i1:
            parts.append(("del", "".join(a[i1:i2])))
        if j2 > j1:
            parts.append(("ins", "".join(b[j1:j2])))
    return parts


def _span(kind: str, text: str) -> str:
    if not text:
        return ""
    if kind == "del":
        return f'<span style="{DELETED}">{_esc(text)}</span>'
    if kind == "ins":
        return f'<span style="{INSERTED}">{_esc(text)}</span>'
    return _esc(text)


def _row_html(row: dict[str, Any]) -> str:
    para = row.get("para")
    before, after = str(row.get("before") or ""), str(row.get("after") or "")
    if row.get("delete"):
        label, body = f"Paragraph {para} (removed)", _span("del", before)
    elif para is None:
        label, body = "New paragraph", _span("ins", after)
    else:
        label, body = ("Opening line" if para == 0 else f"Paragraph {row.get('label') or para}"), "".join(_span(kind, text) for kind, text in word_diff(before, after))
    return f'<div style="margin: 0 0 10px 0;"><b>{_esc(label)}</b><br>{body}</div>'


def _shown(row: dict[str, Any]) -> bool:
    if row.get("delete"):
        return bool(str(row.get("before") or "").strip())
    return str(row.get("before") or "").strip() != str(row.get("after") or "").strip()


def changes_html(rows: list[dict[str, Any]], *, kept_original: list[str] | None = None) -> str:
    kept = {str(k) for k in (kept_original or [])}
    shown = [row for row in rows or [] if isinstance(row, dict) and str(row.get("id")) not in kept and _shown(row)]
    if not shown:
        return ""
    body = "".join(_row_html(row) for row in shown)
    return (
        f'<div style="{FONT} border: 1px solid #c9ced6; border-radius: 6px; padding: 12px 14px;">'
        f'<div style="margin: 0 0 10px 0;"><b>What we changed</b></div>'
        f'<div style="margin: 0 0 12px 0;">{INTRO}</div>{body}</div>'
    )
