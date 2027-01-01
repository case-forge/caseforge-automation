#!/usr/bin/env python3
"Build the status-board snapshot referrer sees at export.example.net."
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

LONDON = ZoneInfo("Europe/London")
NEW_DAYS = 3
ROW_KEYS = ("client", "referred", "contacted", "ws", "filed", "badge", "status")
STATUS_DROPPED = "dropped_out"


def london_date(value: Any) -> str:
    "``YYYY-MM-DD`` (London) for an ISO time or date, \"\" for nothing recorded or a value that is not one."
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) == 10:
        try:
            return dt.date.fromisoformat(text).isoformat()
        except ValueError:
            return ""
    try:
        moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=LONDON)
    return moment.astimezone(LONDON).date().isoformat()


def is_referral_partner(referral_source: Any, intake_source: Any) -> bool:
    "A referral from referrer: the recorded source names it. A blank or any other source is not."
    return any(str(s or "").strip().lower().startswith("referrer") for s in (referral_source, intake_source))


PRIVATE_INTAKE_SOURCES = ("new client button", "added manually", "new client form", "private intake / new client form")
PRIVATE_FLAG = "src_private"
OFF_BOARD_FLAGS = ("transferred", "no_response", "billed")
DROPPED_FLAG = "dropped_out"
DELETE_LATER_RE = re.compile(r"delete[\s_-]*later", re.IGNORECASE)


def is_private(intake_source: Any, flagged: bool = False) -> bool:
    "A private client: ticked Private, or added by hand. Private clients do not go to the partner, so the board leaves them out."
    return bool(flagged) or str(intake_source or "").strip().lower() in PRIVATE_INTAKE_SOURCES


def window_start(today: dt.date) -> dt.date:
    "The first day of last month: a referral on or after it is on the board."
    return (today.replace(day=1) - dt.timedelta(days=1)).replace(day=1)


def window_end(referred: dt.date) -> dt.date:
    "The day a client referred on ``referred`` drops off: the first of the month after next."
    month = referred.month + 1
    return dt.date(referred.year + month // 12, month % 12 + 1, 1)


def project(item: dict[str, Any], today: dt.date) -> dict[str, Any] | None:
    "One board item as the row referrer sees, or None when its referral date is missing, in the future or past the window (this month and last)."
    referred = london_date(item.get("date_joined"))
    if not referred:
        return None
    referred_on = dt.date.fromisoformat(referred)
    age = (today - referred_on).days
    if age < 0 or today >= window_end(referred_on):
        return None
    milestones = item.get("milestones") or {}
    badge = "new" if age < NEW_DAYS else ""
    row = {
        "client": str(item.get("client_name") or "").strip(),
        "referred": referred,
        "contacted": london_date(milestones.get("contacted")),
        "ws": london_date(item.get("initial_ws") or milestones.get("papers_signed")),
        "filed": london_date(milestones.get("filed")),
        "badge": badge,
        "status": STATUS_DROPPED if item.get("dropped_out") else "",
    }
    return row if row["client"] else None


def build_rows(items: list[dict[str, Any]], today: dt.date) -> list[dict[str, Any]]:
    "Projected rows, newest referral first, then by name."
    rows = [r for r in (project(i, today) for i in items) if r]
    return sorted(rows, key=lambda r: (-dt.date.fromisoformat(r["referred"]).toordinal(), r["client"].lower()))


def make_snapshot(rows: list[dict[str, Any]], now: dt.datetime) -> dict[str, Any]:
    today = now.astimezone(LONDON).date()
    return {"generated_at": now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "window_days": (today - window_start(today)).days + 1, "rows": rows}


def write_atomic(path: Path, snapshot: dict[str, Any], group: str = "") -> None:
    "The file is replaced whole, so the web service never reads half of one. ``group``: the group (mode 0640) that"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".snapshot-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")))
        if group:
            shutil.chown(tmp, group=group)
        os.chmod(tmp, 0o640)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


RE_REFERRAL_GAP_DAYS = 14


def re_referral_date(intro: str, referral: str) -> str:
    "The re-referral date (the day the new intro arrived) when ``intro`` is a returning client's, else \"\"."
    day = london_date(intro)
    if not day:
        return ""
    base = london_date(referral)
    if not base:
        return day
    return day if (dt.date.fromisoformat(day) - dt.date.fromisoformat(base)).days >= RE_REFERRAL_GAP_DAYS else ""


def _candidates(today: dt.date) -> list[dict[str, str]]:
    "Open matters on the board, plus a closed one ticked Dropped out (dropped out beats concluded), never one ticked Transferred, No Response or Billed: referrals from the partner inside the window, and returning clients whose new referrer intro"
    import clientdb_sql
    import ops_db
    from onboarding import client_removal
    from onboarding.pipeline.markers import INTRO_NAME_RE

    cutoff = window_start(today).isoformat()
    with ops_db.connect() as conn:
        intros: dict[str, str] = {}
        for matter, day, name in conn.execute(
            "SELECT m.matter_id, m.date, o.name FROM matter_markers m LEFT JOIN onedrive_items o ON o.item_id = m.item_id "
            "WHERE m.marker = 'intro' AND m.date != ''"
        ).fetchall():
            if INTRO_NAME_RE.match(str(name or "")) and str(day) > intros.get(str(matter), ""):
                intros[str(matter)] = str(day)
        private = {str(r[0]) for r in conn.execute("SELECT matter_id FROM matter_flags WHERE flag_name = ? AND is_set = 1", (PRIVATE_FLAG,)).fetchall()}
        left = {
            str(r[0])
            for r in conn.execute(f"SELECT matter_id FROM matter_flags WHERE flag_name IN ({','.join('?' for _ in OFF_BOARD_FLAGS)}) AND is_set = 1", OFF_BOARD_FLAGS).fetchall()
        }
    dropped_now = _dropped_ids()
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT matter_id, canonical_name, referral_sent_at, source_email_sent_at, referral_source, intake_source, live_matter_folder, closed_at, primary_person_id "
            "FROM dbo.matters"
        )
        found = [r for r in cur.fetchall() if r[7] is None or str(r[0]) in dropped_now]
    hidden = client_removal.hidden_ids(None)
    out = []
    for r in found:
        mid = str(r[0])
        if mid in hidden or mid in left or is_private(r[5], mid in private) or DELETE_LATER_RE.search(str(r[6] or "")):
            continue
        joined = str(r[2] or r[3] or "")
        if not is_referral_partner(r[4], r[5]) or london_date(joined) < cutoff:
            back = re_referral_date(intros.get(mid, ""), joined)
            if not back or back < cutoff:
                continue
            joined = back
        out.append({"matter_id": mid, "client_name": str(r[1] or ""), "date_joined": joined, "person": str(r[8] or ""), "left": r[7] is not None or mid in dropped_now})
    from onboarding.pipeline import board_sink

    again = board_sink.second_rows(out)
    return [{k: v for k, v in r.items() if k not in ("person", "left")} for r in out if r["matter_id"] not in again]


def _dropped_ids() -> set[str]:
    "The matters ticked Dropped out."
    return _flagged_ids(DROPPED_FLAG)


def _flagged_ids(flag: str) -> set[str]:
    "The matters with this tick set. An unreadable table says nobody has it, so a failure never marks a live client as gone."
    import ops_db

    try:
        with ops_db.connect() as conn:
            return {str(r[0]) for r in conn.execute("SELECT matter_id FROM matter_flags WHERE flag_name = ? AND is_set = 1", (flag,)).fetchall()}
    except Exception:
        return set()


def build_live(now: dt.datetime | None = None) -> dict[str, Any]:
    from onboarding.pipeline import milestones

    clock = now or dt.datetime.now(dt.timezone.utc)
    today = clock.astimezone(LONDON).date()
    board = milestones.board(matters=_candidates(today))
    dropped = _dropped_ids()
    for item in board["items"]:
        item["dropped_out"] = str(item.get("matter_id")) in dropped
    return make_snapshot(build_rows(board["items"], today), clock)


REPORTS_DIR = Path("/var/lib/export-board-reports")
REPORT_MAX_BYTES = 4 * 1024 * 1024 + 1024


def collect_reports(folder: Path = REPORTS_DIR, take: Any = None) -> int:
    "File the bug reports sent from the board with everyone else's (``vergil.bug_reports``) and remove each file once filed."
    if not folder.is_dir():
        return 0
    if take is None:
        from vergil import bug_reports

        take = bug_reports.take_outside
    filed = 0
    for path in sorted(folder.glob("*.report")):
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as fh:
                info = os.fstat(fh.fileno())
                data = fh.read() if stat.S_ISREG(info.st_mode) and info.st_size <= REPORT_MAX_BYTES else b""
        except OSError:
            data = b""
        first, _, body = data.partition(b"\n")
        try:
            who = str(json.loads(first)["who"])[:200]
        except (ValueError, KeyError, TypeError):
            who = ""
        if who and take(body, who, "status board", when=dt.datetime.fromtimestamp(info.st_mtime, dt.timezone.utc)):
            filed += 1
        path.unlink(missing_ok=True)
    return filed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["write"])
    parser.add_argument("--out", required=True, help="where to write the snapshot JSON")
    parser.add_argument("--group", default="", help="the group that may read it (the web service's)")
    args = parser.parse_args(argv)
    snapshot = build_live()
    write_atomic(Path(args.out), snapshot, args.group)
    print(f"export board snapshot written: {len(snapshot['rows'])} rows")
    try:
        collect_reports()
    except Exception as exc:
        print(f"bug reports not collected: {type(exc).__name__}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
