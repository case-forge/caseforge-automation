from __future__ import annotations

import datetime as dt
import hashlib
import logging
import sqlite3
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping

import ops_db

LOG = logging.getLogger(__name__)

SOURCE_DOCUMENSO, SOURCE_AMEND = "documenso", "amend"
AS_DRAFTED, EDITED, BY_HAND = "as_drafted", "edited", "by_hand"
HOW = (AS_DRAFTED, EDITED, BY_HAND)
VIA_WATCH, VIA_EVIDENCE = "sent_watch", "sent_evidence"
ROUND_STEPS = {"amend"}

_FILE_COLUMNS = (
    "provenance_id, matter_id, source, kind, round, envelope_id, documenso_document_id, drive_item_id, sha256, path, saved_utc, saved_by"
)
_LINK_COLUMNS = "matter_id, step, round, draft_message_id, sent_message_id, sent_internet_message_id, sent_utc, how, source, recorded_utc"


def _program() -> str:
    return Path(sys.argv[0] or "python").name or "python"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()




def envelope_id_for_document(document_id: Any) -> str:
    text = str(document_id or "").strip()
    if not text:
        return ""
    if text.startswith("envelope_"):
        return text
    try:
        from agents import documenso_envelopes as denv

        for row in reversed(denv._load_state()):
            if str(row.get("document_id") or "") == text and row.get("envelope_id"):
                return str(row["envelope_id"])
    except Exception:
        pass
    return ""


def record_saved_file(
    matter_id: Any,
    *,
    source: str,
    kind: str = "",
    round_no: int = 0,
    envelope_id: str = "",
    document_id: Any = "",
    item: Mapping[str, Any] | None = None,
    path: str = "",
    data: bytes | None = None,
    sha256: str = "",
    saved_by: str = "",
    db_path: str | Path | None = None,
) -> bool:
    try:
        digest = str(sha256 or "") or (sha256_hex(data) if data is not None else "")
        document = str(document_id or "").strip()
        envelope = str(envelope_id or "").strip() or (envelope_id_for_document(document) if source == SOURCE_DOCUMENSO else "")
        with ops_db.connect(db_path) as conn:
            conn.execute(
                "INSERT INTO matter_file_provenance (matter_id, source, kind, round, envelope_id, documenso_document_id, drive_item_id, "
                "sha256, path, saved_utc, saved_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(matter_id or ""), str(source), str(kind or ""), int(round_no or 0), envelope, document,
                    str((item or {}).get("id") or ""), digest, str(path or ""), ops_db.utc_now_z(),
                    str(saved_by or _program())[:200],
                ),
            )
            conn.commit()
        return True
    except Exception as exc:
        LOG.warning("provenance: saved file not recorded (%s)", type(exc).__name__)
        return False


def file_rows(matter_id: Any, *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT {_FILE_COLUMNS} FROM matter_file_provenance WHERE matter_id = ? ORDER BY saved_utc DESC, provenance_id DESC",
            (str(matter_id),),
        ).fetchall()
    keys = [k.strip() for k in _FILE_COLUMNS.split(",")]
    return [dict(zip(keys, r)) for r in rows]




def _addresses(values: Iterable[Any]) -> set[str]:
    return {str(v).strip().lower() for v in values or [] if str(v).strip()}


def message_recipients(message: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    for field in ("toRecipients", "ccRecipients", "bccRecipients"):
        for row in message.get(field) or []:
            address = str(((row or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
            if address:
                out.append(address)
    return out


def how_sent(watch_row: Mapping[str, Any] | None, subject: str, recipients: Iterable[str]) -> str:
    if not watch_row:
        return BY_HAND
    if " ".join(str(subject or "").split()) != " ".join(str(watch_row.get("subject") or "").split()):
        return EDITED
    if _addresses(recipients) != _addresses(watch_row.get("recipients") or []):
        return EDITED
    return AS_DRAFTED


def record_link(
    matter_id: Any,
    step: str,
    round_no: int,
    *,
    how: str,
    source: str,
    draft_message_id: str = "",
    sent_message_id: str = "",
    sent_internet_message_id: str = "",
    sent_utc: str = "",
    db_path: str | Path | None = None,
) -> bool:
    if how not in HOW or not str(matter_id or "") or not str(step or ""):
        return False
    try:
        with ops_db.connect(db_path) as conn:
            cur = conn.execute(
                f"INSERT INTO pipeline_sent_links ({_LINK_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(matter_id, step, round) DO UPDATE SET draft_message_id = excluded.draft_message_id, "
                "sent_message_id = excluded.sent_message_id, sent_internet_message_id = excluded.sent_internet_message_id, "
                "sent_utc = excluded.sent_utc, how = excluded.how, source = excluded.source, recorded_utc = excluded.recorded_utc "
                "WHERE NOT (pipeline_sent_links.source = ? AND excluded.source = ?) AND ("
                "pipeline_sent_links.sent_internet_message_id IN ('', excluded.sent_internet_message_id) "
                "OR (pipeline_sent_links.source = ? AND excluded.source = ?)) "
                "AND (pipeline_sent_links.draft_message_id, pipeline_sent_links.sent_message_id, pipeline_sent_links.sent_utc, "
                "pipeline_sent_links.how, pipeline_sent_links.source) IS NOT (excluded.draft_message_id, excluded.sent_message_id, "
                "excluded.sent_utc, excluded.how, excluded.source)",
                (
                    str(matter_id), str(step), int(round_no or 0), str(draft_message_id or ""), str(sent_message_id or ""),
                    str(sent_internet_message_id or "").strip(), str(sent_utc or ""), how, source, ops_db.utc_now_z(),
                    VIA_WATCH, VIA_EVIDENCE, VIA_EVIDENCE, VIA_WATCH,
                ),
            )
            conn.commit()
            return cur.rowcount > 0
    except Exception as exc:
        LOG.warning("provenance: sent link not recorded (%s)", type(exc).__name__)
        return False


def record_from_watch(watch_row: Mapping[str, Any], message: Mapping[str, Any] | None, *, db_path: str | Path | None = None) -> bool:
    message = message or {}
    subject = str((message.get("subject") if "subject" in message else watch_row.get("subject")) or "")
    recipients = message_recipients(message) if any(message.get(f) for f in ("toRecipients", "ccRecipients", "bccRecipients")) else list(watch_row.get("recipients") or [])
    return record_link(
        watch_row.get("matter_id"), str(watch_row.get("step") or ""), int(watch_row.get("round") or 0),
        how=how_sent(watch_row, subject, recipients), source=VIA_WATCH,
        draft_message_id=str(watch_row.get("draft_id") or ""), sent_message_id=str(message.get("id") or ""),
        sent_internet_message_id=str(message.get("internetMessageId") or watch_row.get("internet_message_id") or ""),
        sent_utc=str(message.get("sentDateTime") or watch_row.get("sent_utc") or ""), db_path=db_path,
    )


def _watch_row(internet_message_id: str, db_path: str | Path | None) -> dict[str, Any] | None:
    wanted = str(internet_message_id or "").strip()
    if not wanted:
        return None
    from onboarding.pipeline import sent_watch

    with ops_db.connect(db_path) as conn:
        sent_watch.ensure_table(conn)
        row = conn.execute(
            f"SELECT {sent_watch._COLUMNS} FROM pipeline_sent_watch WHERE internet_message_id = ? ORDER BY watch_id DESC LIMIT 1",
            (wanted,),
        ).fetchone()
    return sent_watch._row(row) if row else None


def record_from_evidence(matter_id: Any, rows: Mapping[str, Mapping[str, Any]], *, db_path: str | Path | None = None) -> int:
    written = 0
    try:
        for step, evidence in (rows or {}).items():
            if not isinstance(evidence, Mapping):
                continue
            hits = list(evidence.get("rounds") or []) if step in ROUND_STEPS else []
            items = [(n, hit) for n, hit in enumerate(hits, 1)] if hits else [(1 if step in ROUND_STEPS else 0, evidence)]
            for ordinal, hit in items:
                imid = str(hit.get("internet_message_id") or "").strip()
                watch = _watch_row(imid, db_path)
                round_no = int(watch.get("round") or 0) if watch and step in ROUND_STEPS else ordinal
                written += record_link(
                    matter_id, str(step), round_no,
                    how=how_sent(watch, str(hit.get("subject") or ""), hit.get("to") or []), source=VIA_EVIDENCE,
                    draft_message_id=str((watch or {}).get("draft_id") or ""), sent_message_id=str(hit.get("message_id") or ""),
                    sent_internet_message_id=imid, sent_utc=str(hit.get("sent") or ""), db_path=db_path,
                )
    except Exception as exc:
        LOG.warning("provenance: sent evidence not recorded (%s)", type(exc).__name__)
    return written


def link_rows(matter_id: Any, *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT {_LINK_COLUMNS} FROM pipeline_sent_links WHERE matter_id = ? ORDER BY sent_utc DESC, step, round",
            (str(matter_id),),
        ).fetchall()
    keys = [k.strip() for k in _LINK_COLUMNS.split(",")]
    return [dict(zip(keys, r)) for r in rows]


def rows_for_matter(matter_id: Any, *, db_path: str | Path | None = None) -> dict[str, list[dict[str, Any]]]:
    return {"files": file_rows(matter_id, db_path=db_path), "sent": link_rows(matter_id, db_path=db_path)}



_HOW_WORDS = {AS_DRAFTED: "our draft, sent as made", EDITED: "our draft, edited before sending", BY_HAND: "written by hand"}


def _sent_action(step: str, round_no: int) -> str:
    label = str(step or "").replace("_", " ").strip() or "pipeline"
    base = f"Sent the {label}" if label.endswith("email") else f"Sent the {label} email"
    return base + (f" (round {round_no})" if round_no else "")


def _when(value: str) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def trail_rows(conn: sqlite3.Connection, since: str, until: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        files = conn.execute(
            f"SELECT {_FILE_COLUMNS} FROM matter_file_provenance WHERE saved_utc >= ? AND saved_utc <= ?", (since, until)
        ).fetchall()
    except sqlite3.Error:
        files = []
    keys = [k.strip() for k in _FILE_COLUMNS.split(",")]
    for r in files:
        row = dict(zip(keys, r))
        came_from = (
            f"Documenso envelope {row['envelope_id'] or '?'} (document {row['documenso_document_id'] or '?'})"
            if row["source"] == SOURCE_DOCUMENSO else f"amendment round {row['round']}"
        )
        out.append({
            "id": f"prov:{row['provenance_id']}", "at": str(row["saved_utc"])[:19] + "Z", "kind": "automation", "who": row["saved_by"] or "unknown",
            "area": "file", "action": f"Saved {row['kind'] or 'file'} from {row['source']}", "what": row["path"], "from": came_from,
            "to": f"item {row['drive_item_id'] or '?'} sha256 {row['sha256'][:16] or '?'}", "where": f"Matter {row['matter_id']}",
            "ip": "", "seen_by": ["ours"], "matter_id": row["matter_id"], "item_id": row["drive_item_id"],
            "_hash": "", "_op": "", "_when": _when(row["saved_utc"]),
        })
    try:
        links = conn.execute(
            f"SELECT {_LINK_COLUMNS} FROM pipeline_sent_links WHERE sent_utc >= ? AND sent_utc <= ?", (since, until)
        ).fetchall()
    except sqlite3.Error:
        links = []
    keys = [k.strip() for k in _LINK_COLUMNS.split(",")]
    for r in links:
        row = dict(zip(keys, r))
        out.append({
            "id": f"sent:{row['matter_id']}:{row['step']}:{row['round']}", "at": str(row["sent_utc"])[:19] + "Z",
            "kind": "person" if row["how"] in (EDITED, BY_HAND) else "automation", "who": _HOW_WORDS.get(row["how"], row["how"]),
            "area": "mail", "action": _sent_action(row["step"], row["round"]),
            "what": row["sent_internet_message_id"], "from": "", "to": "",
            "where": f"Matter {row['matter_id']}", "ip": "", "seen_by": ["ours"], "matter_id": row["matter_id"], "item_id": row["sent_message_id"],
            "_hash": "", "_op": "", "_when": _when(row["sent_utc"]),
        })
    return out
