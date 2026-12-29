from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable

DUPLICATE_REASON = "already_held_identical"
KEPT_FLAG = "copy_kept_with_granted_order"
SAVE, SKIP = "save", "skip"

_ORDER_NAME_RE = re.compile(r"(?<![a-z])(?:order|notice|sealed|directions?)(?![a-z])", re.I)

_DDL = """
CREATE TABLE IF NOT EXISTS held_attachment_hashes (
    matter_id   TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    destination TEXT NOT NULL,
    name        TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT '',
    filed_utc   TEXT NOT NULL,
    PRIMARY KEY (matter_id, sha256, destination)
)
"""


def _now() -> str:
    import datetime as dt

    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _connect(db_path: str | Path | None = None):
    import ops_db

    cm = ops_db.connect(db_path)
    return cm


def record(
    matter_id: str, sha256: str, destination: str, *, name: str = "", source: str = "", db_path: str | Path | None = None
) -> bool:
    matter = str(matter_id or "").strip()
    digest = str(sha256 or "").strip().lower()
    if not matter or not digest:
        return False
    try:
        with _connect(db_path) as conn:
            conn.execute(_DDL)
            conn.execute(
                "INSERT OR IGNORE INTO held_attachment_hashes (matter_id, sha256, destination, name, source, filed_utc) VALUES (?, ?, ?, ?, ?, ?)",
                (matter, digest, str(destination or ""), str(name or ""), str(source or ""), _now()),
            )
        return True
    except (sqlite3.Error, OSError, ImportError):
        return False


def held_hashes(matter_id: str, *, db_path: str | Path | None = None) -> dict[str, str]:
    matter = str(matter_id or "").strip()
    if not matter:
        return {}
    try:
        with _connect(db_path) as conn:
            conn.execute(_DDL)
            rows = conn.execute("SELECT sha256, destination FROM held_attachment_hashes WHERE matter_id = ? ORDER BY filed_utc", (matter,)).fetchall()
        return {str(r[0]): str(r[1]) for r in rows}
    except (sqlite3.Error, OSError, ImportError):
        return {}


def _row_sha(attachment: dict[str, Any]) -> tuple[str, int]:
    from agents import court_attachment_rules as rules

    data = rules.content_bytes(attachment)
    return sha256_bytes(data), len(data)


def _carries_new_order(rows: Iterable[dict[str, Any]]) -> bool:
    return any(r.get("action") == SAVE and not r.get("held") and _ORDER_NAME_RE.search(re.sub(r"[\W_]+", " ", str(r.get("name") or ""))) for r in rows)


def apply(
    decisions: dict[int, dict[str, Any]],
    attachments: list[dict[str, Any]],
    matter_id: str,
    *,
    category: str = "",
    held: dict[str, str] | None = None,
) -> dict[int, dict[str, Any]]:
    ledger = held if held is not None else held_hashes(matter_id)
    out: dict[int, dict[str, Any]] = {k: dict(v) for k, v in decisions.items()}
    if not ledger or not attachments:
        return out
    marked: list[int] = []
    for index, attachment in enumerate(attachments, start=1):
        digest, size = _row_sha(attachment)
        row = out.get(index)
        if row is None:
            row = {"index": index, "name": str(attachment.get("name") or "attachment"), "sha256": digest, "size": size, "action": SAVE, "reason": "not_checked_by_court_rules"}
            out[index] = row
        if row.get("action") == SKIP or not size or digest not in ledger:
            continue
        row["held"] = ledger[digest]
        marked.append(index)
    keep = str(category or "") == "Court" and _carries_new_order(out.values())
    for index in marked:
        row = out[index]
        if keep:
            row["flag"] = KEPT_FLAG
            continue
        row["action"], row["reason"] = SKIP, DUPLICATE_REASON
    return out


def record_filed(
    matter_id: str, attachment: dict[str, Any], destination: str, *, source: str = "email-print-archive", db_path: str | Path | None = None
) -> bool:
    try:
        digest, size = _row_sha(attachment)
    except Exception:
        return False
    if not size:
        return False
    return record(matter_id, digest, destination, name=str(attachment.get("name") or ""), source=source, db_path=db_path)
