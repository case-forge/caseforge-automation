from __future__ import annotations

import datetime as dt
import json
import re
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable

import ops_db
from onboarding import pipeline as pl
from onboarding.pipeline import Context

NMO_CAO_BOOK = "Clients - NMO-CAO"
LONG_NAME = 70
BARS = 4
STALE_DAYS = 7
MEANINGS = (
    "not recognised",
    "folder found, gaps to fix",
    "position unknown",
    "position inferred from files, a person confirms",
    "synced: Case flow can run from here",
)
_PASSED = ("done", pl.NOT_NEEDED)

_HOUSE_FILES = re.compile(
    r"^(intro\b.*\.pdf"
    r"|.*\.zip"
    r"|draft[- ](opening|closing)[- ]client[- ]care.*"
    r"|file[- ]summary[- ]sheet.*"
    r"|justification[- ]for[- ]upliftment.*"
    r"|.*letter[- ]of[- ]authori[sz]ation.*"
    r"|new[- ]client[- ]form.*"
    r"|legal[- ]aid.*)$",
    re.I,
)
_LOA_FILE = re.compile(r"letter[- ]of[- ]authori(?:[sz]ation|ty)", re.I)
_SOS_FILE = re.compile(r"statement[- ]of[- ]service|^fl415", re.I)
_HEARING_FOLDER = re.compile(r"hearing", re.I)


def symbol(level: int) -> str:
    filled = max(0, min(BARS, level))
    return "\U0001F9EC " + "▰" * filled + "▱" * (BARS - filled)


def sync_level(*, folder_found: bool, gaps: bool, unreadable: bool, attention: bool, seen: bool, inferred: bool) -> int:
    if not folder_found:
        return 0
    if gaps or unreadable:
        return 1
    if inferred or attention:
        return 3
    return 4 if seen else 2


def start_at(statuses: dict[str, str], chain: Iterable[str], repeats: Iterable[str] = ()) -> str:
    skip = set(repeats)
    for key in chain:
        if key in skip:
            continue
        if statuses.get(key) not in _PASSED:
            return key
    return ""


def finding(what: str, where: str, fix: str, book: str = "", kind: str = "") -> dict[str, str]:
    return {"what": what, "where": where, "fix": "leave" if book == NMO_CAO_BOOK else fix, "kind": kind}


def infer_done(*, intro_in_prelim: bool, signed_ws: bool, notice: bool, hearing_folder: bool, sos_file: bool, loa: bool = False) -> dict[str, str]:
    out: dict[str, str] = {}
    if intro_in_prelim:
        out["folder"] = "intro PDF is in Preliminary Docs"
    if loa:
        out["email"] = "letter of authority on file"
    if signed_ws:
        for key in ("statement", "email", "amend", "ws_sign"):
            out[key] = "signed witness statement on file"
        if notice:
            out["court_pack"] = "Notice of Acting on file"
    if hearing_folder and signed_ws:
        out["court_email"] = out["court_reply"] = "a hearing folder exists"
    if sos_file and signed_ws:
        out["court_email"] = out["court_reply"] = out["serve"] = out["sos_received"] = "a statement of service is on file"
    return out


def merge_sent(inferred: dict[str, str], sent: dict[str, dict[str, Any]]) -> dict[str, str]:
    out = dict(inferred)
    for key, row in sent.items():
        out.setdefault(key, f"{row.get('label', 'seen in Sent Items')}, {str(row.get('sent') or '')[:10]}")
    return out


def reopened_steps(signed_modified: str, sent: dict[str, dict[str, Any]]) -> list[str]:
    row = sent.get("amend") or {}
    newest = str(row.get("latest") or row.get("sent") or "")
    if signed_modified and newest and newest > signed_modified:
        return ["amend", "ws_sign"]
    return []


def snapshot(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "level": int(row.get("level") or 0),
        "start_number": row.get("start_number"),
        "done": sorted(row.get("done_steps") or []),
        "book": str(row.get("book") or ""),
        "attention": bool(row.get("attention")),
    }


def regressions(baseline: dict[str, Any] | None, now: dict[str, Any], *, ignore_lost: bool = False) -> list[str]:
    if not baseline:
        return []
    out = []
    if now["level"] < baseline.get("level", 0):
        out.append(f"Level fell from {baseline['level']} to {now['level']}")
    before, after = baseline.get("start_number"), now.get("start_number")
    if isinstance(before, int) and isinstance(after, int) and after < before:
        out.append(f"Moved back from step {before} to step {after}")
    lost = [] if ignore_lost else sorted(set(baseline.get("done") or []) - set(now.get("done") or []))
    for key in lost:
        out.append(f"Step '{key}' was done and is not now")
    if now.get("attention") and not baseline.get("attention"):
        out.append("A new problem needs a look")
    if baseline.get("book") and now.get("book") and baseline["book"] != now["book"]:
        out.append(f"Moved from '{baseline['book']}' to '{now['book']}'")
    return out


def is_stale(scanned_utc: str, now: dt.datetime | None = None) -> bool:
    try:
        when = dt.datetime.fromisoformat(str(scanned_utc).replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt.timezone.utc)
        return ((now or dt.datetime.now(dt.timezone.utc)) - when).days >= STALE_DAYS
    except (ValueError, TypeError):
        return True


def contradictions(*, signed_ws: bool, notice: bool, hearing_folder: bool, sos_file: bool) -> list[str]:
    out = []
    if notice and not signed_ws:
        out.append("A Notice of Acting is on file but no signed witness statement")
    if (hearing_folder or sos_file) and not signed_ws:
        out.append("A hearing folder or statement of service is on file but no signed witness statement")
    return out


def _children(ctx: Context, path: str) -> list[dict[str, Any]] | None:
    import graph_files

    try:
        return ctx.cached(f"sync-children:{path}", lambda: graph_files.list_children(path, access_token=ctx.token()).get("value", []))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def _where(ctx: Context, path: str) -> str:
    if not path:
        return ""
    if path.rstrip("/") == ctx.folder_path.rstrip("/"):
        return "matter folder"
    return path[len(ctx.folder_path) + 1 :] if path.startswith(ctx.folder_path + "/") else path


def _expected_at_top(name: str) -> bool:
    return bool(_HOUSE_FILES.match(name.strip()))


def folder_health(ctx: Context) -> tuple[bool, list[dict[str, str]], dict[str, bool]]:
    import graph_files
    from onboarding.pipeline import step_folders

    facts = {"hearing_folder": False, "sos_file": False}
    if not ctx.folder_path:
        return False, [finding("No folder path recorded for the matter", "", "person", ctx.book, "gap")], facts
    top = _children(ctx, ctx.folder_path)
    if top is None:
        return False, [finding("The matter folder does not exist at the recorded path", ctx.folder_path, "person", ctx.book, "gap")], facts
    out: list[dict[str, str]] = []
    for name in step_folders.missing_subfolders(ctx) or []:
        out.append(finding("Standard subfolder missing", name, "auto", ctx.book, "gap"))
    for twin in step_folders.similar_folders(ctx):
        out.append(finding("A similar folder exists elsewhere (possible duplicate)", twin, "person", ctx.book))
    for item in top:
        name = str(item.get("name") or "")
        if "folder" in item:
            if _HEARING_FOLDER.search(name):
                facts["hearing_folder"] = True
            elif not graph_files.folder_kind(name, ctx.surname).kind:
                out.append(finding("Folder is not one of the standard kinds", name, "person", ctx.book))
        elif "file" in item:
            if _SOS_FILE.search(name):
                facts["sos_file"] = True
            elif not _expected_at_top(name):
                out.append(finding("Loose file at the top of the matter folder", name, "person", ctx.book))
        if len(name) > LONG_NAME:
            out.append(finding(f"Name is {len(name)} characters, long enough to break a Windows path", name, "person", ctx.book))
    return True, out, facts


def key_files(ctx: Context) -> tuple[dict[str, str], list[str]]:
    from onboarding.pipeline import court_common, step_unpack

    out: dict[str, str] = {}
    failed: list[str] = []
    try:
        intro = step_unpack.find_intro(ctx)
        where = ""
        if intro:
            parent = str((intro.get("parentReference") or {}).get("path") or "")
            where = "matter folder" if parent.rstrip("/").endswith(ctx.folder_name) else "Preliminary Docs"
        out["intro"] = f"{intro['name']} ({where})" if intro else ""
    except Exception:
        out["intro"] = ""
        failed.append("lookup:intro")
    for label, find in (("signed_ws", court_common.signed_ws), ("notice_of_acting", court_common.notice_pdf)):
        try:
            out[label] = _where(ctx, find(ctx))
        except Exception:
            out[label] = ""
            failed.append(f"lookup:{label}")
    out["loa"] = ""
    try:
        from onboarding.pipeline import markers, step_statement

        if markers.on_record(ctx.matter_id, "loa"):
            out["loa"] = "on record (filed by the system)"
        else:
            for path in (step_statement.prelim_path(ctx), ctx.folder_path):
                hit = next((i for i in (_children(ctx, path) or []) if "file" in i and _LOA_FILE.search(str(i.get("name") or ""))), None)
                if hit:
                    out["loa"] = _where(ctx, f"{path}/{hit['name']}")
                    break
    except Exception:
        failed.append("lookup:loa")
    return out, failed


def _modified(ctx: Context, path: str) -> str | None:
    if not path:
        return ""
    import graph_files

    folder, _, name = path.rpartition("/")
    folder = f"{ctx.folder_path}/{folder}" if folder and not path.startswith("Company_Data/") else (folder or ctx.folder_path)
    try:
        items = graph_files.list_children(folder, access_token=ctx.token()).get("value", [])
    except Exception:
        return None
    return next((str(i.get("lastModifiedDateTime") or "") for i in items if str(i.get("name") or "").lower() == name.lower()), "")


def scan_matter(matter_id: str, *, messages: dict[str, Any] | None = None) -> dict[str, Any]:
    from vergil import case_board

    ctx = pl.load_context(matter_id)
    found, findings, facts = folder_health(ctx)
    views: dict[str, dict[str, Any]] = {}
    files: dict[str, str] = {}
    lookups: list[str] = []
    if found:
        with ThreadPoolExecutor(max_workers=max(1, len(pl.STEPS))) as pool:
            views = dict(zip((s[0] for s in pl.STEPS), pool.map(lambda s: pl._step_view(ctx, *s), pl.STEPS)))
        files, lookups = key_files(ctx)
    live = {k: str(v.get("status") or "") for k, v in views.items()}
    statuses = dict(live)
    live_done = {k for k, st in live.items() if st == "done"}
    stored = {k for k in pl.done_views(matter_id) if k not in pl.REPEAT_STEPS}
    attention_notes: list[str] = []
    suspect: list[str] = []
    for key in stored:
        if live.get(key) and live[key] not in ("done", "unknown", pl.NOT_NEEDED):
            suspect.append(key)
        statuses[key] = "done"
    present = {
        "intro_in_prelim": "Preliminary Docs" in files.get("intro", ""),
        "signed_ws": bool(files.get("signed_ws")),
        "notice": bool(files.get("notice_of_acting")),
        "hearing_folder": facts["hearing_folder"],
        "sos_file": facts["sos_file"],
        "loa": bool(files.get("loa")),
    }
    inferred = infer_done(**present) if found else {}
    sent_state = {"rows": {}, "readable": True, "truncated": False}
    if found:
        try:
            from onboarding.pipeline.sent_evidence import sent_evidence_checked

            sent_state = sent_evidence_checked(matter_id, ctx=ctx, messages=messages)
        except Exception:
            sent_state = {"rows": {}, "readable": False, "truncated": False}
        if sent_state["readable"] and sent_state["rows"]:
            from onboarding.pipeline import provenance

            provenance.record_from_evidence(matter_id, sent_state["rows"])
    sent = sent_state["rows"] or {}
    inferred = merge_sent(inferred, sent)
    attention_notes += [f"Step '{key}' is marked done but its result is not found now" for key in suspect if key not in inferred]
    unreadable_sources = list(lookups) + ([] if sent_state["readable"] else ["sent_items"])
    for key in inferred:
        if statuses.get(key) not in _PASSED:
            statuses[key] = "done"
    modified = _modified(ctx, files.get("signed_ws", "")) if found else ""
    if modified is None:
        unreadable_sources.append("lookup:signed_ws_date")
        modified = ""
    reopened = reopened_steps(modified, sent) if found else []
    for key in reopened:
        inferred.pop(key, None)
        statuses[key] = "todo"
    if reopened:
        attention_notes.append("The client was sent a statement after the signed copy was saved, so it needs amending and signing again")
    for later, earlier in case_board.IMPLIED.items():
        if statuses.get(later) == "done":
            statuses.update({key: "done" for key in earlier if key not in reopened})
    newly = sorted(k for k in inferred if live.get(k) not in ("done", pl.NOT_NEEDED) and k not in stored)
    attention_notes += contradictions(signed_ws=present["signed_ws"], notice=present["notice"], hearing_folder=present["hearing_folder"], sos_file=present["sos_file"])
    for key, where in files.items():
        if where.startswith("Company_Data/"):
            attention_notes.append(f"{key} is in a different folder from the matter's: {where}")
    for note in attention_notes:
        findings.append(finding(note, "", "person", ctx.book, "contradiction"))
    log = pl.events(matter_id)
    seen = bool(stored or log)
    unreadable = [k for k, st in live.items() if st == "unknown"] + unreadable_sources
    newest: dict[str, str] = {}
    for event in log:
        newest.setdefault(str(event["step"]), str(event["status"]))
    failed = [k for k, status in newest.items() if status == "failed" and statuses.get(k) != "done"]
    attention = bool(failed or attention_notes)
    level = sync_level(
        folder_found=found,
        gaps=any(f.get("kind") == "gap" for f in findings),
        unreadable=bool(unreadable),
        attention=attention,
        seen=seen,
        inferred=bool(newly),
    )
    start = start_at(statuses, pl.AUTO_STEPS, pl.REPEAT_STEPS) if found else ""
    return {
        "matter_id": str(matter_id),
        "surname": ctx.surname,
        "book": ctx.book,
        "closed": ctx.closed,
        "level": level,
        "symbol": symbol(level),
        "meaning": MEANINGS[level],
        "start_at": start,
        "start_number": pl.STEP_NUMBERS.get(start),
        "attention": attention,
        "seen_by_caseflow": seen,
        "inferred_steps": {k: inferred[k] for k in newly},
        "done_steps": sorted(k for k, v in statuses.items() if v == "done" and k in pl.AUTO_STEPS),
        "unreadable_steps": unreadable,
        "unreadable_sources": unreadable_sources,
        "sent_truncated": bool(sent_state["truncated"]),
        "failed_steps": failed,
        "key_files": files,
        "findings": findings,
    }


def eligible(matter_ids: Iterable[str], *, removed_ok: bool = False) -> list[str]:
    from vergil import case_board
    import clientdb_sql

    ids = sorted((str(m) for m in matter_ids if str(m).isdigit()), key=int)
    if not ids:
        return []
    gone = set() if removed_ok else case_board.removed(None)
    summaries = clientdb_sql._matter_summaries(ids)
    return [m for m in ids if m not in gone and m in summaries and not summaries[m].get("closed_at")]


def open_matter_ids() -> list[str]:
    from vergil import assignment_board

    return [str(r["matter_id"]) for r in assignment_board.board(include_concluded=False)["cases"] if not r.get("closed")]


def book_matter_ids(book: str) -> list[str]:
    from vergil import assignment_board

    rows = assignment_board.board(include_concluded=False)["cases"]
    return [str(r["matter_id"]) for r in rows if str(r.get("recorded_book") or "") == book and not r.get("closed")]


def scan_matters(
    matter_ids: Iterable[str],
    *,
    removed_ok: bool = False,
    batch: int = 0,
    pause: float = 0,
    progress: Any = None,
) -> list[dict[str, Any]]:
    import time

    ids = eligible(matter_ids, removed_ok=removed_ok)
    messages = None
    if ids:
        try:
            from onboarding.pipeline.sent_evidence import fetch_sent

            messages = fetch_sent()
        except Exception:
            messages = {"messages": [], "truncated": False, "readable": False}
    out = []
    for n, mid in enumerate(ids, 1):
        try:
            row = scan_matter(mid, messages=messages)
        except Exception as exc:
            row = {"matter_id": mid, "surname": "", "level": 0, "symbol": symbol(0), "meaning": f"could not be scanned ({type(exc).__name__})", "start_at": "", "start_number": None, "attention": False, "failed": True, "findings": [], "key_files": {}, "inferred_steps": {}}
        out.append(row)
        if progress:
            progress(n, len(ids), row)
        if batch and pause and n % batch == 0 and n < len(ids):
            time.sleep(pause)
    return sorted(out, key=lambda r: (r["level"], r.get("surname", "")))


def scan_book(book: str, *, include_removed: bool = False, **kwargs: Any) -> list[dict[str, Any]]:
    return scan_matters(book_matter_ids(book), removed_ok=include_removed, **kwargs)


def scan_all(**kwargs: Any) -> list[dict[str, Any]]:
    return scan_matters(open_matter_ids(), **kwargs)


def _load(text: Any, default: Any) -> Any:
    try:
        value = json.loads(text or "")
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _stored(conn, matter_ids: list[str]) -> dict[str, dict[str, Any]]:
    marks = ",".join("?" for _ in matter_ids)
    rows = conn.execute(
        f"SELECT matter_id, level, start_at, attention, scanned_utc, snapshot_json, baseline_json, regressions_json FROM matter_sync_scan WHERE matter_id IN ({marks})",
        matter_ids,
    ).fetchall()
    out = {}
    for r in rows:
        try:
            out[str(r[0])] = {
                "level": int(r[1]), "start_at": str(r[2] or ""), "attention": bool(r[3]), "scanned_utc": str(r[4] or ""),
                "snapshot": _load(r[5], {}), "baseline": _load(r[6], {}), "regressions": [str(x) for x in _load(r[7], [])],
            }
        except (TypeError, ValueError):
            continue
    return out


def annotate(rows: list[dict[str, Any]], *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    ids = [str(r["matter_id"]) for r in rows]
    try:
        with ops_db.connect(db_path) as conn:
            stored = _stored(conn, ids) if ids else {}
    except Exception:
        stored = {}
    for r in rows:
        if r.get("failed") or r.get("unreadable_sources"):
            r["regressions"] = []
            continue
        r["regressions"] = regressions((stored.get(str(r["matter_id"])) or {}).get("baseline"), snapshot(r), ignore_lost=bool(r.get("sent_truncated")))
    return rows


def save(rows: list[dict[str, Any]], *, db_path: str | Path | None = None) -> int:
    now = ops_db.utc_now_z()
    keep = [r for r in rows if not r.get("failed") and not r.get("unreadable_sources")]
    ids = [str(r["matter_id"]) for r in keep]
    with ops_db.connect(db_path) as conn:
        stored = _stored(conn, ids) if ids else {}
        for r in keep:
            mid = str(r["matter_id"])
            snap = snapshot(r)
            baseline = (stored.get(mid) or {}).get("baseline") or {}
            regs = regressions(baseline, snap, ignore_lost=bool(r.get("sent_truncated")))
            if not regs:
                baseline = snap
            r["regressions"] = regs
            conn.execute(
                "INSERT OR REPLACE INTO matter_sync_scan (matter_id, level, start_at, attention, scanned_utc, snapshot_json, baseline_json, regressions_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (mid, int(r["level"]), str(r.get("start_at") or ""), int(bool(r.get("attention"))), now, json.dumps(snap), json.dumps(baseline), json.dumps(regs)),
            )
        conn.commit()
    return len(keep)


def accept(matter_ids: Iterable[str], by: str, *, db_path: str | Path | None = None) -> int:
    who = str(by or "").strip()[:80]
    if not who:
        raise pl.PipelineError("type your name first")
    ids = [str(m) for m in matter_ids if str(m).isdigit()]
    if not ids:
        return 0
    with ops_db.connect(db_path) as conn:
        stored = _stored(conn, ids)
        for mid, row in stored.items():
            conn.execute("UPDATE matter_sync_scan SET baseline_json = ?, regressions_json = '[]' WHERE matter_id = ?", (json.dumps(row["snapshot"]), mid))
        conn.commit()
    for mid in stored:
        pl.log_event(mid, "board", "info", f"Sync state accepted by {who}: regression flags cleared.", who, pl.get_mode(db_path=db_path), db_path=db_path)
    return len(stored)


def saved(matter_ids: Iterable[str], *, db_path: str | Path | None = None, now: dt.datetime | None = None) -> dict[str, dict[str, Any]]:
    ids = [str(m) for m in matter_ids]
    if not ids:
        return {}
    try:
        with ops_db.connect(db_path) as conn:
            stored = _stored(conn, ids)
    except Exception:
        return {}
    out = {}
    for mid, row in stored.items():
        level = max(0, min(BARS, row["level"]))
        out[mid] = {
            "level": level,
            "symbol": symbol(level),
            "meaning": MEANINGS[level],
            "start_at": row["start_at"],
            "start_number": pl.STEP_NUMBERS.get(row["start_at"]),
            "attention": row["attention"],
            "scanned_utc": row["scanned_utc"],
            "regressed": row["regressions"],
            "stale": is_stale(row["scanned_utc"], now),
        }
    return out


def render(rows: list[dict[str, Any]]) -> str:
    lines = []
    for r in rows:
        flag = "  NEEDS A LOOK" if r.get("attention") else ""
        lines.append(f"{r['symbol']}  {r['matter_id']} {r.get('surname', '')} [{r.get('book', '')}]  from step {r.get('start_number') or '-'} ({r['start_at'] or '-'})  {r['meaning']}{flag}")
        files = r.get("key_files") or {}
        if files:
            lines.append("    files: " + "; ".join(f"{k}: {v or 'not found'}" for k, v in files.items()))
        if r.get("unreadable_steps"):
            lines.append("    could not read: " + ", ".join(r["unreadable_steps"]))
        for note in r.get("regressions") or []:
            lines.append(f"    REGRESSED: {note}")
        if r.get("unreadable_sources"):
            lines.append("    not compared, could not read: " + ", ".join(r["unreadable_sources"]))
        for key, why in (r.get("inferred_steps") or {}).items():
            lines.append(f"    inferred done: {key} ({why})")
        for f in r.get("findings", []):
            lines.append(f"    [{f['fix']}] {f['what']}{': ' + f['where'] if f['where'] else ''}")
    return "\n".join(lines)
