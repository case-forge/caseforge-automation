from __future__ import annotations

import re
from typing import Any

from onboarding.pipeline import Context

PLACEHOLDER_PREFIX = "PLACEHOLDER-"
_FILE_WORDS = {
    "opening": re.compile(r"client care letter\s*-\s*opening", re.I),
    "mid": re.compile(r"client care letter\s*-\s*(court outcome|mid)", re.I),
    "closing": re.compile(r"client care letter\s*-\s*closing", re.I),
}


def _item(key: str, label: str, ok: bool, note: str = "") -> dict[str, Any]:
    return {"key": key, "label": label, "ok": bool(ok), "note": note}


def court_reference_state(matter_id: str) -> tuple[str, bool]:
    try:
        import clientdb_sql

        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT ref_value FROM matter_references WHERE matter_id = ? AND ref_type IN ('court_family','court_children','court_ref')",
                (matter_id,),
            )
            values = [str(r[0] or "").strip() for r in cur.fetchall()]
    except Exception:
        return "", False
    real = [v for v in values if v and not v.upper().startswith(PLACEHOLDER_PREFIX)]
    if real:
        return real[0], False
    placeholder = [v for v in values if v]
    return (placeholder[0], True) if placeholder else ("", False)


def checklist(ctx: Context, kind: str, *, hearings: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    items = [
        _item("address", "Client's address", bool(str(ctx.address or "").strip()), "Not on record: the letter will have no address block."),
        _item("email", "Client's email", bool(str(ctx.email or "").strip()), "Not on record: the email draft will have no recipient."),
        _item(
            "reference",
            "Firm's reference",
            bool(str(ctx.company_reference or "").strip()),
            "Not on record: one will be generated and put on the record.",
        ),
    ]
    court_ref, is_placeholder = court_reference_state(ctx.matter_id)
    if is_placeholder:
        items.append(_item("court_reference", "Court reference", False, f"A placeholder ({court_ref}) is on record: replace it when the court gives the number."))
    elif not court_ref:
        items.append(_item("court_reference", "Court reference", False, "Not on record: a placeholder will be used, marked as one."))
    else:
        items.append(_item("court_reference", "Court reference", True))
    items.append(_item("matter", "Matter / order type", bool(str(ctx.order_text or "").strip()), "Not on record: the letter will not name the order."))
    if kind in ("mid", "closing"):
        have = bool(hearings)
        items.append(
            _item(
                "hearing",
                "A hearing on the calendar",
                have,
                "None found: the letter will not be dated from a hearing.",
            )
        )
    return items


def file_present(ctx: Context, kind: str) -> bool:
    try:
        from onboarding.pipeline import court_common as cc

        from onboarding.pipeline import client_letters as cl

        return any(_FILE_WORDS[kind].search(name) for name in [*cc.files_in(ctx, ctx.folder_path), *cl.lexcel_files(ctx)])
    except Exception:
        return False


def ensure_court_reference_placeholder(matter_id: str) -> str:
    court_ref, _is_placeholder = court_reference_state(matter_id)
    if court_ref:
        return ""
    value = f"{PLACEHOLDER_PREFIX}{matter_id}"
    try:
        import datetime as dt

        import clientdb_sql

        now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        with clientdb_sql.get_connection() as conn:
            conn.cursor().execute(
                "INSERT INTO matter_references (matter_id, ref_type, ref_value, ref_value_normalised, source, notes,"
                " is_primary, created_utc, updated_utc) VALUES (?, 'court_ref', ?, ?, 'placeholder', ?, 0, ?, ?)",
                (matter_id, value, value.upper(), "Placeholder: replace it when the court gives the case number.", now, now),
            )
        return value
    except Exception:
        return ""
