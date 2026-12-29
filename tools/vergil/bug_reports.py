from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import re
import sys
import uuid
from pathlib import Path
from typing import Any, Callable

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

import clientdb_sql
from vergil import screenshots

log = logging.getLogger(__name__)

ROUTE = "/client-viewer/bug-reports"
MIGRATION_PATH = TOOLS_DIR / "sql" / "tables" / "0048_bug_feature_reports.sql"
KINDS = ("bug", "feature")
STATUSES = ("open", "done")
LIST_LIMIT = 200
_COLUMNS = ("report_id", "kind", "note", "reporter", "page", "created_utc", "status", "done_by", "done_utc")
_ensured: set[str] = set()


class ReportError(ValueError):
    pass


class BugReportRequest(screenshots.ScreenshotRequest):
    kind: str = Field("bug", max_length=10)


class BugReportStatusRequest(BaseModel):
    report_id: str = Field(..., min_length=1, max_length=64)
    status: str = Field(..., max_length=10)


class BugReportSaved(BaseModel):
    saved: str


class BugReport(BaseModel):
    report_id: str
    kind: str
    note: str
    reporter: str
    page: str
    created_utc: str
    status: str
    done_by: str
    done_utc: str
    picture: str


class BugReportList(BaseModel):
    items: list[BugReport]


def ensure_tables(conn: Any) -> None:
    key = f"sqlite:{clientdb_sql._sqlite_path()}" if clientdb_sql._using_sqlite() else "pg"
    if key in _ensured:
        return
    text = "\n".join(line for line in MIGRATION_PATH.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("--"))
    cursor = conn.cursor()
    for stmt in (s.strip() for s in text.split(";")):
        if stmt:
            cursor.execute(stmt)
    _ensured.add(key)


def _utc(when: dt.datetime) -> str:
    return when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row(values: Any) -> dict[str, str]:
    row = {k: str(v if v is not None else "") for k, v in zip(_COLUMNS, values)}
    row["picture"] = screenshots.name_for(row["report_id"], dt.datetime.fromisoformat(row["created_utc"].replace("Z", "+00:00")))
    return row


def _select(where: str = "", params: tuple[Any, ...] = ()) -> list[dict[str, str]]:
    with clientdb_sql.get_connection() as conn:
        ensure_tables(conn)
        cur = conn.cursor()
        cur.execute(f"SELECT {', '.join(_COLUMNS)} FROM bug_feature_reports {where} ORDER BY created_utc DESC, report_id DESC", params)
        return [_row(r) for r in cur.fetchall()]


def open_reports() -> list[dict[str, str]]:
    return _select("WHERE status = ?", ("open",))


def get(report_id: str) -> dict[str, str]:
    if not re.fullmatch(r"[0-9a-f]{6,32}", str(report_id or "")):
        raise ReportError("unknown report")
    found = _select("WHERE report_id LIKE ?", (report_id + "%",))
    if len(found) != 1:
        raise ReportError("unknown report")
    return found[0]


def submit(report: BugReportRequest, who: str, *, folder: Path, now: dt.datetime) -> str:
    if report.kind not in KINDS:
        raise ReportError("kind must be bug or feature")
    report_id = uuid.uuid4().hex
    name = screenshots.save(report, who, folder, now, report_id)
    try:
        with clientdb_sql.get_connection() as conn:
            ensure_tables(conn)
            conn.cursor().execute(
                "INSERT INTO bug_feature_reports (report_id, kind, note, reporter, page, created_utc, status) VALUES (?, ?, ?, ?, ?, ?, 'open')",
                (report_id, report.kind, report.note.strip(), who, report.page.split("?")[0][:200], _utc(now)),
            )
    except Exception:
        for path in (folder / name, (folder / name).with_suffix(".json")):
            path.unlink(missing_ok=True)
        raise
    return name


_OUTSIDE_KEYS = ("kind", "note", "image", "errors", "browser", "theme", "width", "height")


def take_outside(body: bytes, who: str, page: str, *, when: dt.datetime, folder: Path | None = None) -> bool:
    try:
        sent = json.loads(body.decode("utf-8"))
        report = BugReportRequest(**{k: sent[k] for k in _OUTSIDE_KEYS if k in sent}, page=page)
        if not (report.image or report.note.strip()):
            return False
        submit(report, f"{who} (outside the firm)", folder=folder or screenshots.FOLDER, now=when)
    except (ValueError, TypeError, RecursionError):
        return False
    return True


def set_status(report_id: str, value: str, *, by: str, now: dt.datetime) -> dict[str, str]:
    if value not in STATUSES:
        raise ReportError("status must be open or done")
    full = get(report_id)["report_id"]
    done = value == "done"
    with clientdb_sql.get_connection() as conn:
        conn.cursor().execute(
            "UPDATE bug_feature_reports SET status = ?, done_by = ?, done_utc = ? WHERE report_id = ?",
            (value, by[:120] if done else "", _utc(now) if done else "", full),
        )
    return get(full)


def tidy(folder: Path, now: dt.datetime) -> None:
    try:
        screenshots.prune(folder, now, keep=[r["picture"] for r in open_reports()])
    except Exception as exc:
        log.error("old bug report pictures not removed: %s", type(exc).__name__)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def router(require_token: Callable[..., Any], require_user: Callable[..., str], require_dev: Callable[..., str]) -> APIRouter:
    routes = APIRouter()

    def guarded(work: Callable[[], Any]) -> Any:
        try:
            return work()
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        except Exception as exc:
            log.error("bug report failed: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Bug reports are not available just now") from exc

    @routes.post(ROUTE, response_model=BugReportSaved, dependencies=[Depends(require_token)], summary="Send a bug report or feature request with a picture of the page (anyone signed in)")
    def post_report(report: BugReportRequest, who: str = Depends(require_user)) -> Any:
        if not report.image:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "No picture was sent")
        saved = guarded(lambda: submit(report, who, folder=screenshots.FOLDER, now=_now()))
        tidy(screenshots.FOLDER, _now())
        return {"saved": saved}

    @routes.get(ROUTE, response_model=BugReportList, dependencies=[Depends(require_token), Depends(require_dev)], summary="The open bug reports, newest first (developers only)")
    def get_reports() -> Any:
        return guarded(lambda: {"items": open_reports()[:LIST_LIMIT]})

    @routes.post(ROUTE + "/status", response_model=BugReport, dependencies=[Depends(require_token)], summary="Mark a bug report done, or open again (developers only)")
    def post_status(change: BugReportStatusRequest, who: str = Depends(require_dev)) -> Any:
        return guarded(lambda: set_status(change.report_id, change.status, by=who, now=_now()))

    return routes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The CRM's bug reports, read and closed on this box.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="The open reports, newest first")
    show = sub.add_parser("show", help="One report, with its picture's path and the page details")
    show.add_argument("report_id")
    done = sub.add_parser("done", help="Mark one report done")
    done.add_argument("report_id")
    done.add_argument("--by", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "list":
            for r in open_reports():
                print(f"{r['report_id'][:8]}  {r['created_utc']}  {r['kind']:<7}  {r['page']}  {r['note'][:120]!r}")
            return 0
        if args.cmd == "done":
            print(f"{set_status(args.report_id, 'done', by=args.by, now=_now())['report_id'][:8]} done")
            return 0
        report = get(args.report_id)
        picture = screenshots.FOLDER / report["picture"]
        details = picture.with_suffix(".json")
        report["picture"] = str(picture) if picture.exists() else "none"
        report["details"] = json.loads(details.read_text(encoding="utf-8")) if details.exists() else {}
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    except ReportError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
