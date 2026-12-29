from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

from amend_board import site_module

store = site_module("amend_store")
rules = site_module("statement_rules")

STORE_ENV = "AMEND_BOARD_STORE"
DEFAULT_TTL_DAYS = 5
MAX_TTL_DAYS = 30


class LinkError(ValueError):
    pass


PRODUCTION_STORE = "/mnt/encrypted-data/amend-board/amend-board.sqlite3"


def store_path(db_path: str | Path | None = None) -> Path:
    raw = db_path or os.environ.get(STORE_ENV, "")
    if not str(raw) and Path(PRODUCTION_STORE).is_file():
        raw = PRODUCTION_STORE
    if not str(raw):
        raise LinkError(f"{STORE_ENV} is not set")
    return Path(raw)


def open_store(db_path: str | Path | None = None):
    conn = store.connect(store_path(db_path))
    store.ensure_schema(conn)
    return conn


def _snapshot(doc: dict[str, Any]) -> dict[str, Any]:
    clean = store.clean_doc(doc)
    if not clean["paras"] or not clean.get("title") or not clean.get("truth"):
        raise LinkError("the statement needs a title, a statement of truth and paragraphs")
    for p in clean["paras"]:
        if not isinstance(p.get("text"), str):
            raise LinkError("a paragraph has no text")
        p["edit"] = rules.para_edit_kind(p)
    return clean


def issue_link(matter_id: str, draft_id: str, doc: dict[str, Any], *, ttl_days: int = DEFAULT_TTL_DAYS, now: dt.datetime | None = None, db_path: str | Path | None = None) -> dict[str, str]:
    mid, draft = str(matter_id or "").strip(), str(draft_id or "").strip()[:80]
    if not mid.isdigit():
        raise LinkError("matter_id must be a matter number")
    if not draft:
        raise LinkError("draft_id is needed")
    snapshot = json.dumps(_snapshot(doc), separators=(",", ":"), ensure_ascii=False)
    if len(snapshot.encode("utf-8")) > store.SNAPSHOT_MAX_BYTES:
        raise LinkError("the statement is too large")
    when = now or dt.datetime.now(dt.timezone.utc)
    expires = when + dt.timedelta(days=max(1, min(int(ttl_days), MAX_TTL_DAYS)))
    token = store.new_token()
    conn = open_store(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE links SET state = ?, closed_at = ? WHERE matter_id = ? AND state = ?", (store.REPLACED, store.utc_z(when), mid, store.LIVE))
        conn.execute(
            "INSERT INTO links (token_hash, matter_id, draft_id, state, expires_at, created_at, snapshot_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (store.hash_token(token), mid, draft, store.LIVE, store.utc_z(expires), store.utc_z(when), snapshot),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return {"token": token, "expires_at": store.utc_z(expires)}


def _new_link(conn, mid: str, draft: str, snapshot: str, when: dt.datetime, expires: dt.datetime) -> str:
    link_hash = store.hash_token(store.new_token())
    conn.execute(
        "INSERT INTO links (token_hash, matter_id, draft_id, state, expires_at, created_at, snapshot_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (link_hash, mid, draft, store.LIVE, store.utc_z(expires), store.utc_z(when), snapshot),
    )
    return link_hash


def _round_inputs(matter_id, draft_id, doc, ttl_days, now):
    mid, draft = str(matter_id or "").strip(), str(draft_id or "").strip()[:80]
    if not mid.isdigit():
        raise LinkError("matter_id must be a matter number")
    if not draft:
        raise LinkError("draft_id is needed")
    snapshot = json.dumps(_snapshot(doc), separators=(",", ":"), ensure_ascii=False)
    if len(snapshot.encode("utf-8")) > store.SNAPSHOT_MAX_BYTES:
        raise LinkError("the statement is too large")
    when = now or dt.datetime.now(dt.timezone.utc)
    return mid, draft, snapshot, when, when + dt.timedelta(days=max(1, min(int(ttl_days), MAX_TTL_DAYS)))


def publish_round(matter_id: str, draft_id: str, doc: dict[str, Any], *, new_page: bool = False, ttl_days: int = DEFAULT_TTL_DAYS, now: dt.datetime | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    mid, draft, snapshot, when, expires = _round_inputs(matter_id, draft_id, doc, ttl_days, now)
    conn = open_store(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE links SET state = ?, closed_at = ? WHERE matter_id = ? AND state = ?", (store.REPLACED, store.utc_z(when), mid, store.LIVE))
        page = None if new_page else conn.execute("SELECT page_hash FROM pages WHERE matter_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", (mid,)).fetchone()
        link_hash = _new_link(conn, mid, draft, snapshot, when, expires)
        out: dict[str, Any] = {"expires_at": store.utc_z(expires), "token": ""}
        if page:
            conn.execute("UPDATE pages SET current_link_hash = ? WHERE page_hash = ?", (link_hash, page[0]))
        else:
            token = store.new_token()
            conn.execute("INSERT INTO pages (page_hash, matter_id, current_link_hash, created_at) VALUES (?, ?, ?, ?)", (store.hash_token(token), mid, link_hash, store.utc_z(when)))
            out["token"] = token
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return out


def mark_signed(matter_id: str, *, now: dt.datetime | None = None, db_path: str | Path | None = None) -> int:
    mid = str(matter_id or "").strip()
    if not mid.isdigit():
        return 0
    stamp = store.utc_z(now)
    conn = open_store(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO signings (matter_id, signed_at) VALUES (?, ?) ON CONFLICT(matter_id) DO UPDATE SET signed_at = excluded.signed_at", (mid, stamp))
        done = conn.execute("UPDATE links SET state = ?, closed_at = ? WHERE matter_id = ? AND state = ?", (store.SIGNED, stamp, mid, store.LIVE))
        conn.execute("COMMIT")
        return done.rowcount
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def sweep(*, now: dt.datetime | None = None, db_path: str | Path | None = None) -> dict[str, int]:
    stamp = store.utc_z(now)
    conn = open_store(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        signed = conn.execute(
            "UPDATE links SET state = ?, closed_at = ? WHERE state = ? AND EXISTS "
            "(SELECT 1 FROM signings s WHERE s.matter_id = links.matter_id AND links.created_at < s.signed_at)",
            (store.SIGNED, stamp, store.LIVE),
        ).rowcount
        expired = conn.execute("UPDATE links SET state = ?, closed_at = ? WHERE state = ? AND expires_at <= ?", (store.EXPIRED, stamp, store.LIVE, stamp)).rowcount
        conn.execute("COMMIT")
        return {"signed": signed, "expired": expired}
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
