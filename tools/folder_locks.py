#!/usr/bin/env python3
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import ops_db

log = logging.getLogger(__name__)

CACHE_SECONDS = 5.0
_cache: dict[str, Any] = {"at": 0.0, "key": "", "paths": ()}

_DDL = (
    "CREATE TABLE IF NOT EXISTS locked_folders ("
    "folder_path TEXT PRIMARY KEY, locked_by TEXT NOT NULL, locked_utc TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '')"
)


class FolderLockError(ValueError):
    pass


def _clean(path: str) -> str:
    return "/".join(p for p in str(path or "").replace("\\", "/").split("/") if p.strip()).strip()


def _forget() -> None:
    _cache["at"] = 0.0


def _table(conn) -> None:
    conn.execute(_DDL)


def locked_paths(*, db_path: str | Path | None = None, fresh: bool = False) -> tuple[str, ...]:
    key = str(db_path or "")
    now = time.monotonic()
    if not fresh and _cache["key"] == key and now - float(_cache["at"]) < CACHE_SECONDS:
        return tuple(_cache["paths"])
    try:
        with ops_db.connect(db_path) as conn:
            _table(conn)
            rows = conn.execute("SELECT folder_path FROM locked_folders ORDER BY folder_path").fetchall()
        paths = tuple(str(r[0]) for r in rows)
    except Exception as exc:
        log.warning("locked folders unreadable, none applied: %s", type(exc).__name__)
        paths = ()
    _cache.update(at=now, key=key, paths=paths)
    return paths


def blocked_by(path: str, *, db_path: str | Path | None = None) -> str:
    target = f"/{_clean(path)}/".lower()
    if target == "//":
        return ""
    for locked in locked_paths(db_path=db_path):
        needle = f"/{_clean(locked)}/".lower()
        if needle != "//" and needle in target:
            return locked
    return ""


def listing(*, db_path: str | Path | None = None) -> list[dict[str, str]]:
    try:
        with ops_db.connect(db_path) as conn:
            _table(conn)
            rows = conn.execute("SELECT folder_path, locked_by, locked_utc, reason FROM locked_folders ORDER BY locked_utc DESC").fetchall()
    except Exception as exc:
        log.warning("locked folders unreadable, none listed: %s", type(exc).__name__)
        return []
    return [{"path": str(r[0]), "locked_by": str(r[1]), "locked_utc": str(r[2]), "reason": str(r[3] or "")} for r in rows]


def lock(path: str, by: str, reason: str = "", *, db_path: str | Path | None = None) -> str:
    stored, who = _clean(path), " ".join(str(by or "").split())[:60]
    if not stored:
        raise FolderLockError("a folder path is required")
    if not who:
        raise FolderLockError("by (your name) is required")
    with ops_db.connect(db_path) as conn:
        _table(conn)
        conn.execute(
            "INSERT OR IGNORE INTO locked_folders (folder_path, locked_by, locked_utc, reason) VALUES (?, ?, ?, ?)",
            (stored, who, ops_db.utc_now_z(), " ".join(str(reason or "").split())[:200]),
        )
    _forget()
    _mirror("INSERT INTO dbo.locked_folders (folder_path, locked_by, locked_utc, reason) VALUES (?, ?, ?, ?) ON CONFLICT (folder_path) DO NOTHING",
            (stored, who, ops_db.utc_now_z(), str(reason or "")[:200]))
    return stored


def unlock(path: str, by: str, *, db_path: str | Path | None = None) -> bool:
    stored = _clean(path)
    if not " ".join(str(by or "").split()):
        raise FolderLockError("by (your name) is required")
    with ops_db.connect(db_path) as conn:
        _table(conn)
        cur = conn.execute("DELETE FROM locked_folders WHERE lower(folder_path) = lower(?)", (stored,))
        was = cur.rowcount > 0
    _forget()
    _mirror("DELETE FROM dbo.locked_folders WHERE lower(folder_path) = lower(?)", (stored,))
    return was


def _mirror(sql: str, params: tuple) -> None:
    try:
        import clientdb_sql

        with clientdb_sql.get_connection() as conn:
            conn.cursor().execute(sql, params)
    except Exception as exc:
        log.warning("locked folder mirror skipped: %s", type(exc).__name__)


def restore_from_clientdb(*, db_path: str | Path | None = None) -> int:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT folder_path, locked_by, locked_utc, reason FROM dbo.locked_folders")
        rows = cur.fetchall()
    added = 0
    with ops_db.connect(db_path) as conn:
        _table(conn)
        for path, by, when, reason in rows:
            added += conn.execute(
                "INSERT OR IGNORE INTO locked_folders (folder_path, locked_by, locked_utc, reason) VALUES (?, ?, ?, ?)",
                (str(path), str(by), str(when), str(reason or "")),
            ).rowcount
    _forget()
    return added
