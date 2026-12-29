#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import re

import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from agwu.folder_index import GROUP_WORDS
from billing import billing_items

MINUTES_PER_PAGE = 2
SETTING_KEY = "minutes_per_page"
MAX_MINUTES_PER_PAGE = 60
MIN_NOTE_MINUTES = 6
SCHEDULE = 2
NOTE_CATEGORY = "attendance_preparation"

_KINDS = {
    "in": ("Perusal", "routine_letter_in", "from"),
    "out": ("Preparation", "routine_letter_out", "to"),
}
_SUFFIX = ":an"

DOC_OTHER_MAX = 60
DOC_KINDS = {"application": "application", "witness_statement": "witness statement", "bundle": "bundle", "order": "order", "letter": "letter", "other": "other"}


def minutes_per_page(*, db_path: str | Path | None = None) -> int:
    try:
        import app_settings

        value = app_settings.get_setting("minutes_per_page", db_path=db_path)
    except Exception:
        return MINUTES_PER_PAGE
    return value if isinstance(value, int) and 1 <= value <= MAX_MINUTES_PER_PAGE else MINUTES_PER_PAGE


def set_minutes_per_page(value: Any, by: str = "", *, db_path: str | Path | None = None) -> int:
    import ops_db

    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_MINUTES_PER_PAGE:
        raise billing_items.BillingItemError(f"minutes per page must be a whole number from 1 to {MAX_MINUTES_PER_PAGE}")
    now = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO pipeline_settings (key, value, updated_by, updated_utc) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_by = excluded.updated_by, updated_utc = excluded.updated_utc",
            (SETTING_KEY, str(value), str(by or "").strip()[:80], now),
        )
        conn.commit()
    import app_settings

    app_settings.invalidate()
    return value


def minutes_for(pages: int | None, per_page: int | None = None, *, db_path: str | Path | None = None) -> int:
    try:
        count = int(pages or 0)
    except (TypeError, ValueError):
        return 0
    if count <= 0:
        return 0
    return (per_page or minutes_per_page(db_path=db_path)) * count


def note_minutes(pages: int | None = None, minutes: int | None = None, per_page: int | None = None, *, db_path: str | Path | None = None) -> int:
    try:
        given = int(minutes or 0)
    except (TypeError, ValueError):
        given = 0
    total = given if given > 0 else minutes_for(pages, per_page, db_path=db_path)
    import firm_profile

    return max(total, firm_profile.choice("billing", "minimum_note_minutes", MIN_NOTE_MINUTES)) if total > 0 else 0


def pages_for(minutes: int | None, per_page: int | None = None, *, db_path: str | Path | None = None) -> int:
    try:
        total = int(minutes or 0)
    except (TypeError, ValueError):
        return 0
    if total <= 0:
        return 0
    rate = per_page or minutes_per_page(db_path=db_path)
    return -(-total // rate)


def hours_minutes(total: int) -> str:
    hours, rest = divmod(int(total), 60)
    mins = f"{rest:02d} mins"
    return f"{hours} hour{'s' if hours != 1 else ''} {mins}" if hours else mins


def note_key(dedupe_key: str) -> str:
    base = str(dedupe_key or "").strip()
    return base[: 64 - len(_SUFFIX)] + _SUFFIX if base else ""


def record_letter_note(
    *,
    matter_id: str,
    item_date: str,
    direction: str,
    party: str,
    dedupe_key: str,
    pages: int | None,
    client_name: str = "",
    doc_kind: str | None = None,
    doc_other: str | None = None,
    letter_item_id: str | None = None,
    minutes: int | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    if direction not in _KINDS:
        raise billing_items.BillingItemError(f"direction must be 'out' or 'in', got {direction!r}")
    word, letter_category, preposition = _KINDS[direction]
    key = note_key(dedupe_key)
    if not key:
        raise billing_items.BillingItemError("dedupe_key is required")
    matter = str(matter_id or "").strip()
    for category in (NOTE_CATEGORY, billing_items.TBC_CATEGORY):
        if billing_items.item_id_for_work(matter, key, category, db_path=db_path):
            return None
    label = billing_items.party_labels().get(party, "Others") if party else ""
    minutes = note_minutes(pages, minutes, minutes_per_page(db_path=db_path))
    what = doc_label(doc_kind, doc_other)
    what = "" if what == "letter" else what
    description = f"{word}: {what + ' ' if what else ''}letter {direction}{f' {preposition} {label}' if label else ''}"
    if minutes:
        row = billing_items.record_item(
            matter_id=matter,
            item_date=item_date,
            category=NOTE_CATEGORY,
            description=f"{description} ({int(pages)} page{'s' if int(pages) != 1 else ''}: {hours_minutes(minutes)})" if pages else f"{description} ({hours_minutes(minutes)})",
            minutes=minutes,
            work_id=key,
            client_name=client_name,
            party=party,
            schedule=SCHEDULE,
            db_path=db_path,
        )
    else:
        row = billing_items.record_tbc_item(
            matter_id=matter,
            item_date=item_date,
            description=f"{description}. Rate TBC: the page count is unknown, so the minutes cannot be worked out.",
            work_id=key,
            client_name=client_name,
            db_path=db_path,
        )
    letter_id = letter_item_id or billing_items.item_id_for_work(matter, str(dedupe_key).strip()[:64], letter_category, db_path=db_path)
    if letter_id:
        billing_items.link_items(letter_id, row["item_id"], db_path=db_path)
    return row


def record_letter_with_note(
    *,
    matter_id: str,
    item_date: str,
    direction: str,
    party: str,
    dedupe_key: str,
    pages: int | None,
    client_name: str = "",
    document_url: str = "",
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    letter = billing_items.record_correspondence_item(
        matter_id=matter_id, item_date=item_date, direction=direction, party=party, dedupe_key=dedupe_key,
        client_name=client_name, db_path=db_path,
    )
    note = record_letter_note(
        matter_id=matter_id, item_date=item_date, direction=direction, party=party, dedupe_key=dedupe_key,
        pages=pages, client_name=client_name, db_path=db_path,
    )
    out: dict[str, Any] = {"letter": letter, "note": note}
    if document_url:
        for line in (letter, note):
            if line is not None:
                billing_items.set_document_url(line["item_id"], document_url, db_path=db_path)
    if letter is not None or note is not None:
        drafts = queue_notes(
            matter_id=matter_id, item_date=item_date, direction=direction, party=party, dedupe_key=dedupe_key,
            pages=pages, db_path=db_path,
        )
        if drafts:
            out["drafts"] = drafts
    return out


def queue_notes(
    *,
    matter_id: str,
    item_date: str,
    direction: str,
    party: str,
    dedupe_key: str,
    pages: int | None,
    letter_item_id: str | None = None,
    doc_kind: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, str]:
    try:
        matter = str(matter_id or "").strip()
        letter_id = letter_item_id or billing_items.item_id_for_work(
            matter, str(dedupe_key).strip()[:64], _KINDS[direction][1], db_path=db_path
        )
        key = note_key(dedupe_key)
        note_id = billing_items.item_id_for_work(matter, key, NOTE_CATEGORY, db_path=db_path) or billing_items.item_id_for_work(
            matter, key, billing_items.TBC_CATEGORY, db_path=db_path
        )
        if not letter_id or not note_id:
            return {}
        from documents import attendance_note_drafts

        return attendance_note_drafts.queue_letter_notes(
            matter_id=matter, direction=direction, party=party, dedupe_key=dedupe_key, pages=pages, item_date=item_date,
            letter_item_id=letter_id, note_item_id=note_id, doc_kind=doc_kind, db_path=db_path,
        )
    except Exception:
        import logging

        logging.getLogger(__name__).warning("letter notes not queued", exc_info=True)
        return {}


def record_for_letter_item(
    *,
    letter_item: dict[str, Any],
    direction: str,
    dedupe_key: str,
    pages: int | None,
    party: str = "client",
    client_name: str = "",
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    matter = str(letter_item.get("matter_id") or "")
    note = record_letter_note(
        matter_id=matter, item_date=str(letter_item.get("item_date") or ""), direction=direction, party=party,
        dedupe_key=dedupe_key, pages=pages, client_name=client_name, letter_item_id=str(letter_item["item_id"]), db_path=db_path,
    )
    drafts = queue_notes(
        matter_id=matter, item_date=str(letter_item.get("item_date") or ""), direction=direction, party=party,
        dedupe_key=dedupe_key, pages=pages, letter_item_id=str(letter_item["item_id"]), db_path=db_path,
    )
    return {"note": note, "drafts": drafts}


def pages_of_pdf(data: bytes) -> int | None:
    import tempfile

    try:
        from documents import hearing_bundle_lookup

        with tempfile.TemporaryDirectory(prefix="letter-pages-") as tmp:
            path = Path(tmp) / "letter.pdf"
            path.write_bytes(data)
            return int(hearing_bundle_lookup.count_pdf_pages(path)) or None
    except Exception:
        return None


def clean_doc_other(text: object) -> str | None:
    cleaned = " ".join(str(text or "").split())[:DOC_OTHER_MAX].strip()
    return cleaned or None


def doc_label(doc_kind: str | None, doc_other: object = None) -> str:
    if str(doc_kind or "") == "other":
        typed = clean_doc_other(doc_other)
        if typed:
            return typed
    return DOC_KINDS.get(str(doc_kind or ""), "")


def set_doc_other(draft_id: str, doc_other: object, *, db_path: str | Path | None = None) -> None:
    import ops_db

    typed = clean_doc_other(doc_other)
    if not typed:
        return
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO an_letter_meta (draft_id, doc_other) VALUES (?, ?) "
            "ON CONFLICT(draft_id) DO UPDATE SET doc_other = excluded.doc_other",
            (str(draft_id), typed),
        )


def get_doc_other(draft_id: str, *, db_path: str | Path | None = None) -> str | None:
    import ops_db

    with ops_db.connect(db_path) as conn:
        row = conn.execute("SELECT doc_other FROM an_letter_meta WHERE draft_id = ?", (str(draft_id),)).fetchone()
    return (row[0] or None) if row else None


def validate_meta(doc_kind: str | None, pages: int | None) -> None:
    if doc_kind is not None and doc_kind not in DOC_KINDS:
        raise billing_items.BillingItemError(f"doc_kind must be one of {sorted(DOC_KINDS)}, got {doc_kind!r}")
    if pages is not None and (isinstance(pages, bool) or not isinstance(pages, int) or not 1 <= pages <= 5000):
        raise billing_items.BillingItemError("pages must be a whole number from 1 to 5000")


def set_meta(draft_id: str, doc_kind: str | None, pages: int | None, *, db_path: str | Path | None = None) -> None:
    import ops_db

    validate_meta(doc_kind, pages)
    if doc_kind is None and pages is None:
        return
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO an_letter_meta (draft_id, doc_kind, pages) VALUES (?, ?, ?) "
            "ON CONFLICT(draft_id) DO UPDATE SET doc_kind = excluded.doc_kind, pages = excluded.pages",
            (str(draft_id), doc_kind, pages),
        )


def get_meta(draft_id: str, *, db_path: str | Path | None = None) -> dict[str, Any]:
    import ops_db

    with ops_db.connect(db_path) as conn:
        row = conn.execute("SELECT doc_kind, pages FROM an_letter_meta WHERE draft_id = ?", (str(draft_id),)).fetchone()
    return {"doc_kind": row[0] if row else None, "pages": row[1] if row else None}


ATTENDANCE_FOLDERS = ("FLA", "CA")
_FOLDER_WORDS = GROUP_WORDS
CUSTOM_FOLDER_MAX = 60


def clean_folder(value: Any) -> str:
    text = re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|{}\x00-\x1f]', " ", str(value or ""))).strip(" .")[:CUSTOM_FOLDER_MAX].strip()
    if not text or ".." in text:
        return ""
    words = set(re.findall(r"[a-z]+", text.lower()))
    groups = [code for code, names in _FOLDER_WORDS.items() if words & {n.lower() for n in names}]
    if len(groups) > 1:
        return ""
    if groups and words <= {n.lower() for n in _FOLDER_WORDS[groups[0]]} | {"and", "or", "attendance", "notes", "note"}:
        return groups[0]
    return text


def is_custom_folder(choice: str) -> bool:
    return bool(choice) and choice not in ATTENDANCE_FOLDERS


def set_folder(draft_id: str, folder: Any, *, db_path: str | Path | None = None) -> None:
    import ops_db

    chosen = clean_folder(folder)
    if not chosen:
        return
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO an_letter_meta (draft_id, attendance_folder) VALUES (?, ?) "
            "ON CONFLICT(draft_id) DO UPDATE SET attendance_folder = excluded.attendance_folder",
            (str(draft_id), chosen),
        )


def get_folder(draft_id: str, *, db_path: str | Path | None = None) -> str:
    import ops_db

    with ops_db.connect(db_path) as conn:
        row = conn.execute("SELECT attendance_folder FROM an_letter_meta WHERE draft_id = ?", (str(draft_id),)).fetchone()
    return clean_folder(row[0] if row else "")


def clean_note_date(value: Any, *, today: "dt.date | None" = None) -> str:
    import datetime as dt

    from london_time import london_today

    text = str(value or "").strip()
    if not text:
        return ""
    try:
        day = dt.date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("the date of the note must be a real day, as YYYY-MM-DD") from exc
    if day > (today or london_today()):
        raise ValueError("the date of the note cannot be in the future")
    if day < dt.date(2020, 1, 1):
        raise ValueError("the date of the note is too long ago")
    return day.isoformat()


def set_note_date(draft_id: str, value: Any, *, db_path: str | Path | None = None) -> None:
    import ops_db

    day = clean_note_date(value)
    if not day:
        return
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO an_letter_meta (draft_id, note_date) VALUES (?, ?) "
            "ON CONFLICT(draft_id) DO UPDATE SET note_date = excluded.note_date",
            (str(draft_id), day),
        )


def get_note_date(draft_id: str, *, db_path: str | Path | None = None) -> str:
    import ops_db

    with ops_db.connect(db_path) as conn:
        row = conn.execute("SELECT note_date FROM an_letter_meta WHERE draft_id = ?", (str(draft_id),)).fetchone()
    return str(row[0] or "") if row else ""


_LINK_FIELDS = ("letter_item_id", "note_item_id", "pair_key", "linked_draft_id", "auto_activity")


def set_links(draft_id: str, *, db_path: str | Path | None = None, **fields: str | None) -> None:
    import ops_db

    unknown = set(fields) - set(_LINK_FIELDS)
    if unknown:
        raise billing_items.BillingItemError(f"unknown link field(s): {sorted(unknown)}")
    given = {k: v for k, v in fields.items() if v is not None}
    if not given:
        return
    with ops_db.connect(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO an_letter_meta (draft_id) VALUES (?)", (str(draft_id),))
        sets = ", ".join(f"{k} = ?" for k in given)
        conn.execute(f"UPDATE an_letter_meta SET {sets} WHERE draft_id = ?", (*given.values(), str(draft_id)))


def get_links(draft_id: str, *, db_path: str | Path | None = None) -> dict[str, str]:
    import ops_db

    with ops_db.connect(db_path) as conn:
        row = conn.execute(f"SELECT {', '.join(_LINK_FIELDS)} FROM an_letter_meta WHERE draft_id = ?", (str(draft_id),)).fetchone()
    return {k: str((row[i] if row else "") or "") for i, k in enumerate(_LINK_FIELDS)}


def drafts_for_pair_key(pair_key: str, *, db_path: str | Path | None = None) -> list[str]:
    import ops_db

    with ops_db.connect(db_path) as conn:
        rows = conn.execute("SELECT draft_id FROM an_letter_meta WHERE pair_key = ? ORDER BY draft_id", (str(pair_key),)).fetchall()
    return [str(r[0]) for r in rows]
