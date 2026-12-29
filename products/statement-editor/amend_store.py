from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from pathlib import Path
from typing import Any

LIVE, SUBMITTED, SIGNED, EXPIRED, REPLACED = "live", "submitted", "signed", "expired", "replaced"
STATES = (LIVE, SUBMITTED, SIGNED, EXPIRED, REPLACED)

TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
SNAPSHOT_MAX_BYTES = 512 * 1024
SUBMISSION_MAX_BYTES = 256 * 1024
VIEWS_PER_LINK_MAX = 200
EVENTS_PER_LINK_MAX = 300
REPORTS_PER_LINK_MAX = 10
EVENT_NAMES = ("loa", "sign", "sign_open", "blocked", "amend", "edit_para", "edit_chip", "edit_detail", "undo", "faq", "finish", "clock",
               "err_sign_needs_loa", "err_amend_needs_loa", "err_sign_while_amending", "err_amend_after_sign", "err_link_ended", "err_popup_blocked", "err_not_sent", "err_link_refused",
               "guide_start", "guide_hide", "guide_back", "guide_done", "help")
EVENT_N_MAX = 999

DOC_KEYS = ("title", "truth", "names", "occupations", "questions", "paras", "addressWithheld", "people", "facts", "highlights", "sign_url", "loa_url", "round", "loa_signed", "amend_only", "last_changes")
LAST_CHANGES_MAX = 60
PARA_KEYS = ("n", "text", "lead", "kind", "fixed", "label", "edit")
PERSON_KEYS = ("key", "role", "name", "dob", "who")
FACT_KEYS = ("key", "label", "value")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS links (
    token_hash    TEXT PRIMARY KEY,
    matter_id     TEXT NOT NULL,
    draft_id      TEXT NOT NULL,
    state         TEXT NOT NULL CHECK (state IN ('live','submitted','signed','expired','replaced')),
    expires_at    TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    closed_at     TEXT,
    snapshot_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_links_matter ON links (matter_id, state);
CREATE TABLE IF NOT EXISTS pages (
    page_hash         TEXT PRIMARY KEY,
    matter_id         TEXT NOT NULL,
    current_link_hash TEXT NOT NULL REFERENCES links (token_hash),
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pages_matter ON pages (matter_id);
CREATE TABLE IF NOT EXISTS submissions (
    token_hash   TEXT PRIMARY KEY REFERENCES links (token_hash),
    submitted_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    pulled_at    TEXT
);
CREATE TABLE IF NOT EXISTS signings (
    matter_id TEXT PRIMARY KEY,
    signed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS views (
    view_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    at         TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    action     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_views_link ON views (token_hash);
CREATE TABLE IF NOT EXISTS events (
    event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    at         TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    name       TEXT NOT NULL,
    n          INTEGER
);
CREATE INDEX IF NOT EXISTS idx_events_link ON events (token_hash);
CREATE TABLE IF NOT EXISTS reports (
    report_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    at         TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    body       BLOB NOT NULL,
    pulled_at  TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_links_one_live ON links (matter_id) WHERE state = 'live';
CREATE TRIGGER IF NOT EXISTS links_closed_stays_closed BEFORE UPDATE OF state ON links
WHEN OLD.state <> 'live'
BEGIN SELECT RAISE(ABORT, 'a closed link never changes state again'); END;
CREATE TRIGGER IF NOT EXISTS links_time_and_identity_fixed BEFORE UPDATE OF token_hash, matter_id, expires_at, created_at ON links
BEGIN SELECT RAISE(ABORT, 'a link''s identity and time never change'); END;
"""


def utc_z(when: dt.datetime | None = None) -> str:
    when = when or dt.datetime.now(dt.timezone.utc)
    return when.astimezone(dt.timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_z(text: str) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=5, isolation_level=None)
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)




def _pick(row: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(row, dict):
        return {}
    return {k: row[k] for k in keys if k in row and isinstance(row[k], (str, int, bool)) and row[k] is not None}


def clean_doc(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {k: raw[k] for k in ("title", "truth") if isinstance(raw.get(k), str)}
    out["addressWithheld"] = raw.get("addressWithheld") is True
    for key in ("names", "occupations"):
        out[key] = [x for x in raw.get(key) or [] if isinstance(x, str)]
    out["questions"] = [{"para": q["para"], "text": q["text"]} for q in raw.get("questions") or [] if isinstance(q, dict) and isinstance(q.get("para"), int) and isinstance(q.get("text"), str)]
    out["paras"] = [_pick(p, PARA_KEYS) for p in raw.get("paras") or []]
    out["people"] = [_pick(p, PERSON_KEYS) for p in raw.get("people") or []]
    out["facts"] = [_pick(f, FACT_KEYS) for f in raw.get("facts") or []]
    hl = raw.get("highlights")
    out["highlights"] = {str(k): [_pick(r, ("s", "e", "kind", "label")) for r in v] for k, v in hl.items() if isinstance(v, list)} if isinstance(hl, dict) else {}
    last = raw.get("last_changes")
    if isinstance(last, list):
        out["last_changes"] = [
            {"n": c["n"], "before": c["before"], "after": c["after"] if isinstance(c.get("after"), str) else None}
            for c in last[:LAST_CHANGES_MAX]
            if isinstance(c, dict) and isinstance(c.get("n"), int) and not isinstance(c.get("n"), bool) and isinstance(c.get("before"), str)
        ]
    rnd = raw.get("round")
    if isinstance(rnd, int) and not isinstance(rnd, bool) and 1 <= rnd <= 99:
        out["round"] = rnd
    out["loa_signed"] = raw.get("loa_signed") is True
    out["amend_only"] = raw.get("amend_only") is True
    for key in ("sign_url", "loa_url"):
        url = raw.get(key)
        if isinstance(url, str) and url.startswith("https://") and len(url) <= 600:
            out[key] = url
    return out




def _target(conn: sqlite3.Connection, token: str) -> tuple[str, str | None]:
    well_formed = isinstance(token, str) and TOKEN_RE.fullmatch(token) is not None
    digest = hash_token(token if well_formed else "")
    if not well_formed:
        return digest, None
    page = conn.execute("SELECT current_link_hash FROM pages WHERE page_hash = ?", (digest,)).fetchone()
    return (page[0], digest) if page else (digest, None)


def find_live(conn: sqlite3.Connection, token: str, now: dt.datetime | None = None) -> dict[str, Any] | None:
    well_formed = isinstance(token, str) and TOKEN_RE.fullmatch(token) is not None
    digest, _page = _target(conn, token)
    row = conn.execute("SELECT token_hash, matter_id, draft_id, state, expires_at, snapshot_json FROM links WHERE token_hash = ?", (digest,)).fetchone()
    stored = row[0] if row else "0" * 64
    same = hmac.compare_digest(stored, digest)
    if not (well_formed and row and same and row[3] == LIVE):
        return None
    expires = parse_z(row[4])
    if expires is None or (now or dt.datetime.now(dt.timezone.utc)) >= expires:
        return None
    return {"token_hash": digest, "matter_id": row[1], "draft_id": row[2], "expires_at": row[4], "snapshot": json.loads(row[5])}


def find_received(conn: sqlite3.Connection, token: str) -> dict[str, Any] | None:
    digest, page = _target(conn, token)
    if page is None:
        return None
    row = conn.execute("SELECT l.state, l.snapshot_json FROM links l JOIN pages p ON p.current_link_hash = l.token_hash WHERE p.page_hash = ?", (page,)).fetchone()
    if not row or row[0] != SUBMITTED:
        return None
    rnd = json.loads(row[1]).get("round")
    return {"round": rnd if isinstance(rnd, int) and not isinstance(rnd, bool) else 1}


def record_view(conn: sqlite3.Connection, token_hash: str, action: str, now: dt.datetime | None = None) -> None:
    (count,) = conn.execute("SELECT COUNT(*) FROM views WHERE token_hash = ?", (token_hash,)).fetchone()
    if count < VIEWS_PER_LINK_MAX:
        conn.execute("INSERT INTO views (at, token_hash, action) VALUES (?, ?, ?)", (utc_z(now), token_hash, action))


def record_event(conn: sqlite3.Connection, token_hash: str, name: str, n: int | None = None, now: dt.datetime | None = None) -> bool:
    if name not in EVENT_NAMES or not (n is None or (isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= EVENT_N_MAX)):
        return False
    (count,) = conn.execute("SELECT COUNT(*) FROM events WHERE token_hash = ?", (token_hash,)).fetchone()
    if count >= EVENTS_PER_LINK_MAX:
        return False
    conn.execute("INSERT INTO events (at, token_hash, name, n) VALUES (?, ?, ?, ?)", (utc_z(now), token_hash, name, n))
    return True


def reportable(conn: sqlite3.Connection, token: str) -> str | None:
    link = find_live(conn, token)
    if link is not None:
        return link["token_hash"]
    return _target(conn, token)[0] if find_received(conn, token) is not None else None


def record_report(conn: sqlite3.Connection, token_hash: str, body: bytes, now: dt.datetime | None = None) -> bool:
    (count,) = conn.execute("SELECT COUNT(*) FROM reports WHERE token_hash = ?", (token_hash,)).fetchone()
    if count >= REPORTS_PER_LINK_MAX:
        return False
    conn.execute("INSERT INTO reports (at, token_hash, body) VALUES (?, ?, ?)", (utc_z(now), token_hash, body))
    return True


def has_event(conn: sqlite3.Connection, token_hash: str, name: str) -> bool:
    return conn.execute("SELECT 1 FROM events WHERE token_hash = ? AND name = ? LIMIT 1", (token_hash, name)).fetchone() is not None


def submit(conn: sqlite3.Connection, token: str, payload: dict[str, Any], now: dt.datetime | None = None) -> bool:
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    if len(body.encode("utf-8")) > SUBMISSION_MAX_BYTES:
        return False
    when = now or dt.datetime.now(dt.timezone.utc)
    conn.execute("BEGIN IMMEDIATE")
    try:
        link = find_live(conn, token, when)
        if link is None:
            conn.execute("ROLLBACK")
            return False
        conn.execute("INSERT INTO submissions (token_hash, submitted_at, payload_json) VALUES (?, ?, ?)", (link["token_hash"], utc_z(when), body))
        done = conn.execute("UPDATE links SET state = ?, closed_at = ? WHERE token_hash = ? AND state = ?", (SUBMITTED, utc_z(when), link["token_hash"], LIVE))
        if done.rowcount != 1:
            conn.execute("ROLLBACK")
            return False
        conn.execute("COMMIT")
        return True
    except sqlite3.Error:
        conn.execute("ROLLBACK")
        return False
