from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ops_db

MARKS = ("client_informed", "papers_sent", "opponent_served", "bundle_sent", "brief_sent")
SCAN_LIMIT = 15
CHECKED_KEY = "court_prep_checked"
_BUNDLE_RE = re.compile(r"^\s*bundle\b", re.IGNORECASE)
_BRIEF_RE = re.compile(r"^\s*brief to counsel\b", re.IGNORECASE)


def ensure_table(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS court_prep_marks ("
        "hearing_id INTEGER NOT NULL, mark TEXT NOT NULL, at_utc TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', "
        "PRIMARY KEY (hearing_id, mark))"
    )


def stored(hearing_ids: Iterable[int], *, db_path: Any = None) -> dict[int, dict[str, str]]:
    ids = sorted({int(h) for h in hearing_ids})
    out: dict[int, dict[str, str]] = {h: {} for h in ids}
    if not ids:
        return out
    with ops_db.connect(db_path) as conn:
        ensure_table(conn)
        for start in range(0, len(ids), 400):
            chunk = ids[start : start + 400]
            sql = f"SELECT hearing_id, mark, at_utc FROM court_prep_marks WHERE hearing_id IN ({', '.join('?' for _ in chunk)})"
            for hid, mark, at in conn.execute(sql, tuple(chunk)).fetchall():
                out[int(hid)][str(mark)] = str(at)
    return out


def record(hearing_id: int, mark: str, at: str, source: str, *, db_path: Any = None) -> bool:
    if mark not in MARKS or not at:
        raise ValueError("not a Court Prep mark, or no time")
    with ops_db.connect(db_path) as conn:
        ensure_table(conn)
        cur = conn.execute("INSERT OR IGNORE INTO court_prep_marks (hearing_id, mark, at_utc, source) VALUES (?, ?, ?, ?)", (int(hearing_id), mark, at, source))
        conn.commit()
        return cur.rowcount > 0


def _norm(value: Any) -> str:
    from onboarding.pipeline import milestones

    return milestones.normalise_time(value)


def derive(
    ctx: Any,
    listed_utc: str,
    rows: list[dict[str, Any]],
    court_email: str,
    attachments: Callable[[Any, str], list[str]],
    process_server: str = "",
    sos_times: Iterable[str] = (),
    previous_day: str = "",
) -> dict[str, tuple[str, str]]:
    from onboarding.pipeline import milestones as ms

    surname = str(getattr(ctx, "surname", "") or "").strip()
    client = str(getattr(ctx, "email", "") or "").strip().lower()
    court = str(court_email or "").strip().lower()
    needles = [n for n in (surname, getattr(ctx, "company_reference", ""), getattr(ctx, "matter_id", "")) if str(n or "").strip()]
    listed = _norm(listed_utc)
    found: dict[str, tuple[str, str]] = {}
    served = sorted(at for at in (ms._after_joined({"sentDateTime": when}, listed) for when in sos_times) if at)
    if served:
        found["opponent_served"] = (served[0], "statement of service received from referrer")
    if not surname or not listed:
        return found
    server = str(process_server or "").strip().lower()
    candidates = []
    for r in rows:
        if ms.is_auto_reply(r):
            continue
        sent = ms._after_joined(r, listed)
        if sent:
            candidates.append((sent, r))
    candidates.sort(key=lambda pair: pair[0])

    def names_of(r: dict[str, Any]) -> list[str]:
        if not r.get("hasAttachments"):
            return []
        try:
            return list(attachments(ctx, str(r.get("id") or "")))
        except Exception:
            return []

    def mentions_client(r: dict[str, Any], names: list[str], keys: list[str]) -> bool:
        return any(ms._mentions(text, k) for text in [str(r.get("subject") or ""), *names] for k in keys)

    for sent, r in candidates:
        to = ms._to_addresses(r)
        names = None
        if "client_informed" not in found and client and client in to and r.get("hasAttachments"):
            found["client_informed"] = (sent, "sent to the client with papers attached")
        if "papers_sent" not in found and server and server in to:
            names = names if names is not None else names_of(r)
            if mentions_client(r, names, needles):
                found["papers_sent"] = (sent, "papers sent to referrer for service")
        if ("bundle_sent" not in found or "brief_sent" not in found) and sent[:10] > previous_day and r.get("hasAttachments") and not (client and to == {client}):
            names = names if names is not None else names_of(r)
            if "bundle_sent" not in found and any(_BUNDLE_RE.match(n) for n in names) and mentions_client(r, names, [surname]):
                found["bundle_sent"] = (sent, "bundle attached to a sent email")
            if "brief_sent" not in found and not (court and court in to) and any(_BRIEF_RE.match(n) for n in names) and mentions_client(r, names, [surname]):
                found["brief_sent"] = (sent, "brief to counsel attached to a sent email")
    return found


def scan(
    hearings: list[dict[str, Any]] | None = None,
    *,
    today: dt.date | None = None,
    limit: int = SCAN_LIMIT,
    now: dt.datetime | None = None,
    db_path: Any = None,
    load_context: Callable[[str], Any] | None = None,
    sent_rows: Callable[[Any, str], list[dict[str, Any]] | None] | None = None,
    court_email_of: Callable[[str], str] | None = None,
    attachments: Callable[[Any, str], list[str]] | None = None,
    process_server: str | None = None,
    sos_of: Callable[[Any], list[str]] | None = None,
) -> dict[str, int]:
    import json

    from onboarding.pipeline import milestones as ms
    from vergil import court_prep

    clock = now or dt.datetime.now(dt.timezone.utc)
    today = today or court_prep.london_today()
    if hearings is None:
        hearings = court_prep.read_hearings(today)
    hearings = list(hearings)
    clean = court_prep.clean_hearings(hearings, today)
    have = stored([h["hearing_id"] for h in clean], db_path=db_path)
    raw = ops_db.get_meta(CHECKED_KEY, db_path=db_path) if hasattr(ops_db, "get_meta") else None
    try:
        checked = dict(json.loads(raw)) if raw else {}
    except ValueError:
        checked = {}
    due = sorted((h for h in clean if any(m not in have.get(int(h["hearing_id"]), {}) for m in MARKS)), key=lambda h: (checked.get(str(h["hearing_id"]), ""), int(h["hearing_id"])))
    out = {"visited": 0, "written": 0, "failed": 0}

    def default_context(mid: str) -> Any:
        from onboarding import pipeline as pl

        return pl.load_context(mid)

    def default_rows(ctx: Any, surname: str) -> list[dict[str, Any]] | None:
        return ms._sent_rows(ctx, surname, None)

    def default_court(mid: str) -> str:
        from onboarding.matter_court import get_matter_court_email

        return str(get_matter_court_email(mid, mailbox_search=False)[0] or "")

    def default_server() -> str:
        from agents.order_intake import DEFAULT_PROCESS_SERVER_EMAIL

        return str(DEFAULT_PROCESS_SERVER_EMAIL)

    def default_sos(ctx: Any) -> list[str]:
        from onboarding.pipeline import court_common as cc

        return [str(t.get("received_utc") or "") for t in cc.triggers(ctx, "sos", include_consumed=True)]

    ctx_of, rows_of, court_of = load_context or default_context, sent_rows or default_rows, court_email_of or default_court
    server = process_server if process_server is not None else default_server()
    sos_for = sos_of or default_sos
    for h in due[: max(0, int(limit))]:
        hid = int(h["hearing_id"])
        checked[str(hid)] = clock.isoformat()
        try:
            ctx = ctx_of(str(h["matter_id"]))
            rows = rows_of(ctx, str(getattr(ctx, "surname", "") or ""))
            out["visited"] += 1
            for mark, (when, source) in derive(
                ctx,
                str(h.get("created_utc") or ""),
                rows or [],
                court_of(str(h["matter_id"])),
                attachments or ms._attachment_names,
                process_server=server,
                sos_times=sos_for(ctx),
                previous_day=court_prep.previous_sitting_day(h, hearings),
            ).items():
                if mark not in have.get(hid, {}) and record(hid, mark, when, source, db_path=db_path):
                    out["written"] += 1
        except Exception as exc:
            out["failed"] += 1
            print(f"Court Prep scan: a hearing could not be read ({type(exc).__name__})", file=sys.stderr)
    try:
        ops_db.set_meta(CHECKED_KEY, json.dumps(checked), db_path=db_path)
    except Exception as exc:
        print(f"Court Prep scan: check times not saved ({type(exc).__name__})", file=sys.stderr)
    return out
