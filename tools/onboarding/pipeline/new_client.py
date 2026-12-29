from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from onboarding import pipeline
from onboarding.pipeline import LIVE_BASE, Context, PipelineError, log_event, surname_of
from onboarding.pipeline import court_common as cc
import firm_profile

CLOSED_BASE = firm_profile.load_profile().closed_library_root
DEFAULT_BOOK = cc.NMO_CAO_BOOK
STEPS = ("record", "folder", "statement", "email")
BY = "Case flow"
SCAN_DAYS = 14
SCAN_LIMIT = 25
SIMILAR_FIRST_NAME_SCORE = 80
NOTICE_KIND = "new_client"

_ILLEGAL_NAME_CHARS = re.compile(r'[\\/:*?"<>|#%~&{}]')
_NAME_SUFFIX = re.compile(r"\s*(?:-\s*referrer|\(\s*[ra]\s*\))\s*$", re.I)




def folder_name_for(client_name: str) -> str:
    return re.sub(r"\s+", " ", _ILLEGAL_NAME_CHARS.sub("", str(client_name or ""))).strip(" .")


def _strip_suffix(name: str) -> str:
    text = str(name or "").strip()
    while _NAME_SUFFIX.search(text):
        text = _NAME_SUFFIX.sub("", text).strip()
    return text


def _key(name: str) -> str:
    return re.sub(r"[^a-z]", "", str(name or "").lower())


def _first(name: str) -> str:
    return (str(name or "").split() or [""])[0].lower()


def similar_name(folder: str, client_name: str) -> bool:
    surname = surname_of(client_name).lower()
    if not surname or surname not in _strip_suffix(folder).lower():
        return False
    try:
        from rapidfuzz import fuzz

        return fuzz.ratio(_first(folder), _first(client_name)) >= SIMILAR_FIRST_NAME_SCORE
    except Exception:
        return _first(folder) == _first(client_name)


def client_folder_location(path: str) -> tuple[str, str] | None:
    for base in (LIVE_BASE, CLOSED_BASE):
        if not path.startswith(base + "/"):
            continue
        rest = [p for p in path[len(base) + 1 :].split("/") if p]
        closed = base == CLOSED_BASE
        book = "Closed files" if closed else rest[0] if rest else ""
        parts = rest if closed else rest[1:]
        if len(parts) == 1:
            return book, parts[0]
        if len(parts) == 2 and ("concluded" in parts[0].lower() or closed):
            return f"{book} / {parts[0]}", parts[1]
        return None
    return None




def earlier_matter_folders(matter_id: str) -> list[tuple[str, str]]:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT m2.matter_id, m2.live_matter_folder FROM dbo.matters m1 "
            "JOIN dbo.matters m2 ON m2.primary_person_id = m1.primary_person_id AND m2.matter_id <> m1.matter_id "
            "WHERE m1.matter_id = ? AND COALESCE(m2.live_matter_folder, '') <> ''",
            (int(matter_id),),
        )
        return [(str(r[0]), str(r[1])) for r in cur.fetchall()]


def locate(client_name: str, matter_id: str, own_path: str = "") -> dict[str, list[dict[str, Any]]]:
    import ops_db

    wanted = _key(client_name)
    exact: list[dict[str, Any]] = []
    similar: list[dict[str, Any]] = []
    seen = {own_path.lower()} if own_path else set()
    surname = surname_of(client_name)
    rows = ops_db.search_onedrive_items(surname.title(), folders_only=True, limit=400) if surname else []
    for row in rows:
        path = ops_db.normalise_graph_path(str(row.get("path") or ""))
        place = client_folder_location(path)
        if place is None or path.lower() in seen:
            continue
        seen.add(path.lower())
        entry = {"book": place[0], "name": place[1], "path": path, "kind": "same name"}
        if wanted and _key(_strip_suffix(place[1])) == wanted:
            exact.append(entry)
        elif similar_name(place[1], client_name):
            similar.append({**entry, "kind": "similar name"})
    earlier = []
    for other_id, path in earlier_matter_folders(matter_id):
        path = ops_db.normalise_graph_path(path)
        place = client_folder_location(path)
        if place is None or path.lower() in seen:
            continue
        seen.add(path.lower())
        earlier.append({"book": place[0], "name": place[1], "path": path, "kind": f"earlier matter {other_id}"})
    return {"exact": exact, "similar": similar, "earlier": earlier}


def recorded_folder_exists(ctx: Context) -> bool:
    if not ctx.folder_path:
        return False
    import graph_files

    def read() -> bool:
        try:
            graph_files.metadata(ctx.folder_path, access_token=ctx.token())
            return True
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return False
            raise

    return bool(ctx.cached("place:recorded-exists", read))



PLACED = "placed"
CREATE = "create"
FLAG = "flag"
BLOCKED = "blocked"


def assess(ctx: Context) -> dict[str, Any]:
    plan: dict[str, Any] = {"outcome": BLOCKED, "reason": "", "folder_name": "", "destination_path": "", "found": []}
    if ctx.closed:
        plan["reason"] = "This matter is closed."
        return plan
    if ctx.folder_path and recorded_folder_exists(ctx):
        plan.update(outcome=PLACED, destination_path=ctx.folder_path)
        return plan
    name = folder_name_for(ctx.client_name)
    if len(name.split()) < 2:
        plan["reason"] = "The client's name needs a first name and a surname before a folder can be named."
        return plan
    found = locate(ctx.client_name, ctx.matter_id, own_path=ctx.folder_path)
    hits = found["exact"] + found["earlier"] + found["similar"]
    if hits:
        plan["outcome"] = FLAG
        plan["found"] = hits
        plan["reason"] = (
            "No folder was made: "
            + "; ".join(f"{h['book']} / {h['name']} ({h['kind']})" for h in hits[:4])
            + " already exists. Check whether it is the same person, then link or make the folder by hand."
        )
        return plan
    plan.update(outcome=CREATE, folder_name=name, destination_path=f"{LIVE_BASE}/{DEFAULT_BOOK}/{name}")
    return plan




def link_record(matter_id: str, new_path: str, expected_old: str) -> bool:
    import ops_db
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE dbo.matters SET live_matter_folder = ?, updated_utc = ? WHERE matter_id = ? AND COALESCE(live_matter_folder, '') = ?",
            (new_path, ops_db.utc_now_z(), int(matter_id), expected_old or ""),
        )
        rowcount = getattr(cur, "rowcount", -1)
        changed = (rowcount if rowcount != -1 else 1) > 0
    if changed:
        ops_db.upsert_matter_onedrive_root(matter_id=matter_id, folder_path=new_path, root_name=DEFAULT_BOOK, source="new_client.place")
    return changed


def place(ctx: Context, plan: dict[str, Any]) -> str:
    import graph_files
    from onboarding.pipeline import step_folders

    if plan["outcome"] != CREATE:
        raise PipelineError(plan["reason"] or "There is nothing to place.")
    parent = f"{LIVE_BASE}/{DEFAULT_BOOK}"
    out = graph_files.create_client_folder(
        parent, plan["folder_name"], ctx.surname, order_types=step_folders.attendance_types(ctx.order_info), access_token=ctx.token(),
        folder_map=step_folders.map_for(ctx),
    )
    errors = len(out.get("errors", []))
    linked = link_record(ctx.matter_id, plan["destination_path"], ctx.folder_path)
    ctx.folder_path = plan["destination_path"]
    ctx._cache.clear()
    tail = "" if linked else " The record could not be pointed at it: link it by hand."
    more = f" {errors} subfolder(s) could not be made." if errors else ""
    return f"Made {DEFAULT_BOOK} / {plan['folder_name']} with the standard folders.{more}{tail}"




def _step_view(ctx: Context, key: str) -> dict[str, Any]:
    return pipeline._module(key).status(ctx)


def _last_run(matter_id: str, key: str) -> dict[str, Any] | None:
    return next((e for e in pipeline.active_events(matter_id) if e["step"] == key and e["status"] in ("ok", "failed")), None)


def _utc(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _statement_edited_since(ctx: Context, last: dict[str, Any]) -> bool:
    if "placeholder text" not in str(last.get("summary") or ""):
        return False
    try:
        import graph_files
        from onboarding.pipeline import step_statement

        item = graph_files.metadata(f"{step_statement.prelim_path(ctx)}/{step_statement.output_name(ctx)}", access_token=ctx.token())
        saved, failed = _utc(item.get("lastModifiedDateTime", "")), _utc(last.get("created_utc", ""))
        return bool(saved and failed and saved > failed)
    except Exception:
        return False


def _log_once(matter_id: str, step: str, status: str, summary: str, by: str) -> None:
    newest = next((e for e in pipeline.active_events(matter_id) if e["step"] == step), None)
    if newest and newest["status"] == status and newest["summary"] == summary[:300]:
        return
    log_event(matter_id, step, status, summary, by, "auto")


def record_sex(ctx: Context) -> str:
    try:
        from maintenance import backfill_client_sex

        done = backfill_client_sex.run([str(ctx.matter_id)], apply=True, by="Claude (new client)", read_papers=False)
        return next((str(e.get("source") or "") for e in done if e.get("written")), "")
    except Exception as exc:
        print(f"new client {ctx.matter_id}: sex not recorded ({type(exc).__name__})", file=sys.stderr)
        return ""


def run_steps(ctx: Context, *, by: str = BY) -> tuple[list[dict[str, str]], str]:
    ran: list[dict[str, str]] = []
    for key in STEPS:
        view = _step_view(ctx, key)
        if view.get("status") in ("done", pipeline.NOT_NEEDED):
            continue
        last = _last_run(ctx.matter_id, key)
        if last and last["status"] == "failed" and not (key == "email" and _statement_edited_since(ctx, last)):
            return ran, f"{key}: {pipeline.WAITING_PREFIX}the last run stopped ({str(last.get('summary') or 'no reason given')[:160]})"
        if not view.get("can_run"):
            return ran, f"{key}: {view.get('summary', 'waiting')}"
        out = pipeline.run_step(ctx.matter_id, key, by, mode="auto", ctx=ctx)
        ran.append({"step": key, "ok": str(out["ok"]), "message": out["message"]})
        ctx._cache.clear()
        if not out["ok"]:
            return ran, f"{key}: {out['message']}"
        after = _step_view(ctx, key)
        if after.get("status") not in ("done", pipeline.NOT_NEEDED):
            return ran, f"{key}: {after.get('summary', 'not finished')}"
    return ran, ""


def process(matter_id: str, *, by: str = BY, dry_run: bool = False) -> dict[str, Any]:
    ctx = pipeline.load_context(matter_id)
    plan = assess(ctx)
    out: dict[str, Any] = {"matter_id": ctx.matter_id, "outcome": plan["outcome"], "placed": "", "steps": [], "stopped": plan["reason"]}
    if dry_run:
        return out
    if plan["outcome"] == CREATE:
        try:
            out["placed"] = place(ctx, plan)
        except Exception as exc:
            out["stopped"] = f"The folder was not made: {pipeline._plain(exc)}"
            plan["outcome"] = out["outcome"] = BLOCKED
        else:
            log_event(ctx.matter_id, "place", "ok", out["placed"], by, "auto")
    elif plan["outcome"] == FLAG:
        _log_once(ctx.matter_id, "place", "failed", plan["reason"], by)
    if plan["outcome"] in (PLACED, CREATE):
        record_sex(ctx)
        ran, stopped = run_steps(ctx, by=by)
        out["steps"], out["stopped"] = ran, stopped
    pipeline.forget_cached(ctx.matter_id)
    notice(ctx, out)
    return out


def notice_summary(out: dict[str, Any], ctx: Context) -> str:
    if out["outcome"] in (FLAG, BLOCKED):
        return str(out["stopped"])[:300]
    if out["stopped"]:
        return f"Folder in {DEFAULT_BOOK if not ctx.book else ctx.book}. Stopped at {out['stopped']}"[:300]
    return f"Folder in {ctx.book or DEFAULT_BOOK}, intro and documents saved, statement drafted, email draft ready to send."


def notice(ctx: Context, out: dict[str, Any]) -> None:
    try:
        from vergil import attention_store

        key = f"new-client:{ctx.matter_id}"
        summary = notice_summary(out, ctx)
        item = attention_store.record(
            kind=NOTICE_KIND, message_key=key, matter_id=ctx.matter_id, who=ctx.client_name,
            subject="New referrer client", summary=summary, importance="normal", label="new client",
        )
        if not item.get("created"):
            attention_store.refresh_summary(key, summary)
    except Exception as exc:
        print(f"new-client notice failed: {type(exc).__name__}", file=sys.stderr)




def pending_matters(*, days: int = SCAN_DAYS, limit: int = SCAN_LIMIT) -> list[str]:
    from vergil import intake_tray

    recent = intake_tray.list_recent(days=days, limit=limit * 4)
    out = []
    for item in recent["items"]:
        mid = str(item["matter_id"])
        done = [e for e in pipeline.events(mid, limit=200) if e["step"] == "email" and e["status"] == "ok"]
        if not done:
            out.append(mid)
    return out[:limit]


def scan(*, dry_run: bool = False) -> dict[str, Any]:
    try:
        matters = pending_matters()
    except Exception as exc:
        return {"matters": 0, "error": type(exc).__name__}
    results = []
    for mid in matters:
        try:
            results.append(process(mid, dry_run=dry_run))
        except Exception as exc:
            results.append({"matter_id": mid, "outcome": "error", "stopped": type(exc).__name__})
    return {"matters": len(matters), "created": sum(1 for r in results if r.get("placed")), "flagged": sum(1 for r in results if r.get("outcome") == FLAG), "results": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"New referrer clients: {pipeline.step_span(STEPS[0], STEPS[-1])}.")
    sub = parser.add_subparsers(dest="command", required=True)
    sc = sub.add_parser("scan", help="Process every pending new client")
    sc.add_argument("--dry-run", action="store_true", help="Say what would happen; write nothing")
    one = sub.add_parser("run", help="Process one matter")
    one.add_argument("--matter", required=True)
    one.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "scan":
        print(json.dumps(scan(dry_run=args.dry_run), indent=2, default=str))
    else:
        print(json.dumps(process(args.matter, dry_run=args.dry_run), indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
