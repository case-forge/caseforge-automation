from __future__ import annotations

import contextlib
import datetime as dt
import json
import sys
import time
from typing import Any, Callable, Iterator

AUTO_SCAN_KEY = "casework_scans.auto_scan_started"
AUTO_SCAN_EVERY_MINUTES = 55
BOARD_REFRESH_KEY = "casework_scans.board_refresh"
BOARD_REFRESH_LIMIT = 25
BOARD_REFRESH_GAP_SECONDS = 1800
_DRAFTED = {"court_email": {"court_email"}, "email": {"email", "ws_sign"}, "ws_sign": {"email", "ws_sign"}}
WARM_ACTIVE_DAYS = 14
WARM_AFTER_SECONDS = 1200.0
WARM_LIMIT = 15
WARM_BUDGET_SECONDS = 300.0


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def auto_scan_due(*, now: dt.datetime | None = None, db_path: Any = None) -> bool:
    import ops_db

    try:
        last = ops_db.get_meta(AUTO_SCAN_KEY, db_path=db_path)
        started = dt.datetime.fromisoformat(str(last)) if last else None
    except Exception:
        return True
    if started is None:
        return True
    return (now or _now()) - started >= dt.timedelta(minutes=AUTO_SCAN_EVERY_MINUTES)


def _mark_auto_scan_started(now: dt.datetime, *, db_path: Any = None) -> None:
    import ops_db

    try:
        ops_db.set_meta(AUTO_SCAN_KEY, now.isoformat(), db_path=db_path)
    except Exception as exc:
        print(f"Auto scan time not saved: {type(exc).__name__}", file=sys.stderr)


def _step(summary: dict[str, Any], key: str, label: str, run: Callable[[], Any]) -> None:
    try:
        summary[key] = run()
    except Exception as exc:
        summary[f"{key}_error"] = f"{type(exc).__name__}"
        print(f"{label} failed: {type(exc).__name__}", file=sys.stderr)


def _auto_scan() -> Any:
    from onboarding import pipeline as intake_pipeline

    return intake_pipeline.auto_scan()


def _new_clients() -> Any:
    from onboarding.pipeline import new_client

    return {k: v for k, v in new_client.scan().items() if k != "results"}


def _legal_aid() -> Any:
    from onboarding.pipeline import legal_aid_declaration

    return legal_aid_declaration.scan_all()


def _milestone_backfill() -> Any:
    from onboarding.pipeline import milestones

    return milestones.backfill()


def closed_matter_ids() -> set[str]:
    import clientdb_sql
    from vergil import client_edits

    with clientdb_sql.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT matter_id FROM matters WHERE closed_at IS NOT NULL")
        ids = {str(row[0]) for row in cursor.fetchall()}
    flags = client_edits.list_flag_rows(["dropped_out", "transferred"])
    return ids | {matter for (matter, _flag), row in flags.items() if row["is_set"]}


def _envelope_sweep() -> Any:
    from agents import documenso_envelopes as denv

    if not denv.api_enabled():
        return "off"
    result = denv.sweep_stale_envelopes(closed_matter_ids())
    return {**result, "voided": len(result["voided"])}


def _court_prep_marks() -> Any:
    from onboarding.pipeline import court_prep_marks

    return court_prep_marks.scan()


def _arm_pending() -> Any:
    from onboarding.pipeline import send_gate

    return send_gate.arm_pending()


def _marker_sweep() -> Any:
    from onboarding.pipeline import marker_sweep

    return marker_sweep.sweep()


@contextlib.contextmanager
def _counting_graph_calls() -> Iterator[dict[str, int]]:
    import graph_files
    import graph_mail_safe_ops
    import telemetry_sqlite

    counter = {"calls": 0}
    originals = [(m, m.record_graph_api_call) for m in (telemetry_sqlite, graph_mail_safe_ops) if hasattr(m, "record_graph_api_call")]

    def wrap(original: Callable[..., Any]) -> Callable[..., Any]:
        def counted(*args: Any, **kwargs: Any) -> Any:
            counter["calls"] += 1
            return original(*args, **kwargs)

        return counted

    for module, original in originals:
        module.record_graph_api_call = wrap(original)
    try:
        yield counter
    finally:
        for module, original in originals:
            module.record_graph_api_call = original


def _drafted_not_seen_sent(matter_id: str, column: str, *, db_path: Any = None) -> bool:
    from onboarding import pipeline as pl

    wanted = _DRAFTED.get(column, set())
    for event in pl.events(matter_id, db_path=db_path):
        if event["step"] == "reset":
            break
        if event["step"] in wanted and event["status"] == "ok":
            return True
    return False


def _read_checked(db_path: Any) -> dict[str, str]:
    import ops_db

    try:
        raw = ops_db.get_meta(BOARD_REFRESH_KEY, db_path=db_path)
        data = json.loads(raw) if raw else {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def board_refresh_candidates(*, now: dt.datetime, db_path: Any = None) -> list[str]:
    from vergil import case_board

    checked = _read_checked(db_path)
    due: list[tuple[str, str]] = []
    for item in case_board.board(db_path=db_path)["items"]:
        matter_id = str(item["matter_id"])
        if item.get("waiting") or item.get("step") not in _DRAFTED:
            continue
        last = checked.get(matter_id, "")
        try:
            if last and (now - dt.datetime.fromisoformat(last)).total_seconds() < BOARD_REFRESH_GAP_SECONDS:
                continue
        except ValueError:
            last = ""
        if _drafted_not_seen_sent(matter_id, str(item["step"]), db_path=db_path):
            due.append((last, matter_id))
    due.sort()
    return [matter_id for _last, matter_id in due[:BOARD_REFRESH_LIMIT]]


def board_refresh(*, now: dt.datetime | None = None, db_path: Any = None) -> dict[str, Any]:
    import ops_db
    from onboarding import pipeline as pl

    now = now or _now()
    ids = board_refresh_candidates(now=now, db_path=db_path)
    read = failed = found = waiting = 0
    checked = _read_checked(db_path)
    with _counting_graph_calls() as graph:
        for matter_id in ids:
            checked[matter_id] = now.isoformat()
            try:
                before = pl.outside_done(matter_id)
                picture = pl.pipeline(matter_id, fresh=False)
                found += len(pl.outside_done(matter_id) - before)
                waiting += 1 if (picture.get("waiting") or {}).get("state") else 0
                read += 1
            except Exception as exc:
                failed += 1
                print(f"Board refresh: a matter could not be read ({type(exc).__name__})", file=sys.stderr)
    try:
        ops_db.set_meta(BOARD_REFRESH_KEY, json.dumps(checked), db_path=db_path)
    except Exception as exc:
        print(f"Board refresh times not saved: {type(exc).__name__}", file=sys.stderr)
    return {"matters": read, "failed": failed, "found": found, "waiting": waiting, "graph_calls": graph["calls"]}


def _recent_activity(matter_ids: list[str], *, since: dt.datetime, db_path: Any = None) -> dict[str, str]:
    import ops_db

    wanted = set(matter_ids)
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT matter_id, MAX(created_utc) FROM pipeline_events WHERE created_utc >= ? GROUP BY matter_id",
            (since.strftime("%Y-%m-%dT%H:%M:%S"),),
        ).fetchall()
    return {str(mid): str(last) for mid, last in rows if str(mid) in wanted}


def warm_candidates(*, now: dt.datetime, db_path: Any = None) -> list[str]:
    from onboarding import pipeline as pl
    from onboarding.pipeline import billed
    from vergil import case_board

    on_board = [str(item["matter_id"]) for item in case_board.board(db_path=db_path)["items"]]
    active = _recent_activity(on_board, since=now - dt.timedelta(days=WARM_ACTIVE_DAYS), db_path=db_path)
    due: list[tuple[float, str, str]] = []
    for matter_id, last in active.items():
        if billed.is_billed(matter_id)[0]:
            continue
        age = pl.open_seen_age(matter_id, db_path=db_path)
        if age >= WARM_AFTER_SECONDS:
            due.append((age, last, matter_id))
    due.sort(key=lambda row: row[1], reverse=True)
    due.sort(key=lambda row: row[0], reverse=True)
    return [matter_id for _age, _last, matter_id in due[:WARM_LIMIT]]


def warm_open_matters(*, now: dt.datetime | None = None, db_path: Any = None, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    from onboarding import pipeline as pl

    if pl.get_mode(db_path=db_path) != "auto":
        return {"mode": "manual", "candidates": 0, "warmed": 0, "failed": 0, "over_budget": 0, "graph_calls": 0, "seconds": 0.0}
    now = now or _now()
    ids = warm_candidates(now=now, db_path=db_path)
    warmed = failed = over = 0
    start = clock()
    with _counting_graph_calls() as graph:
        for matter_id in ids:
            if clock() - start >= WARM_BUDGET_SECONDS:
                over += 1
                continue
            try:
                pl.pipeline(matter_id, db_path=db_path)
                warmed += 1
            except Exception as exc:
                failed += 1
                print(f"Warm-up: a matter could not be read ({type(exc).__name__})", file=sys.stderr)
    return {
        "mode": "auto", "candidates": len(ids), "warmed": warmed, "failed": failed, "over_budget": over,
        "graph_calls": graph["calls"], "seconds": round(clock() - start, 1),
    }


def run(*, now: dt.datetime | None = None, db_path: Any = None) -> dict[str, Any]:
    now = now or _now()
    summary: dict[str, Any] = {}
    if auto_scan_due(now=now, db_path=db_path):
        _mark_auto_scan_started(now, db_path=db_path)
        _step(summary, "intake_pipeline", "Intake pipeline scan", _auto_scan)
    else:
        summary["intake_pipeline"] = "not due"
    _step(summary, "new_clients", "New client pass", _new_clients)
    _step(summary, "legal_aid_scan", "Legal aid scan", _legal_aid)
    _step(summary, "board_refresh", "Board refresh", board_refresh)
    _step(summary, "warm_open", "Warm-up", warm_open_matters)
    _step(summary, "milestone_backfill", "Milestone backfill", _milestone_backfill)
    _step(summary, "arm_pending", "Arm pending drafts", _arm_pending)
    _step(summary, "court_prep_marks", "Court Prep sends", _court_prep_marks)
    _step(summary, "marker_sweep", "Marker sweep", _marker_sweep)
    _step(summary, "envelope_sweep", "Envelope sweep", _envelope_sweep)
    return summary
