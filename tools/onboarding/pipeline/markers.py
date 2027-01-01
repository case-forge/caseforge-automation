from __future__ import annotations

import datetime as dt
import re
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import ops_db
from onboarding.pipeline import Context, load_context
from onboarding.pipeline import step_statement

MARKERS_TTL_SECONDS = 300.0
STORE_RECHECK = dt.timedelta(hours=24)
INTRO_NAME_RE = re.compile(r"^intro.*\.pdf$", re.I)
NEW_CLIENT_FORM_RE = re.compile(r"((new[\s_'-]*client('?s)?[\s_'-]*form)|((?<![a-z])ncf(?![a-z]))).*\.(pdf|docx)$", re.I)
NAMES = ("loa", "initial_ws", "intro")
NO_FOLDER = "no_folder"
FOLDER_NOT_FOUND = "folder_not_found"
UNSEARCHABLE_REASONS = {NO_FOLDER: "No folder recorded", FOLDER_NOT_FOUND: "Recorded folder not found"}
_STORE_KEY = {"initial_ws": "initial_ws_signed"}
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def marker(status: str, date: str = "", url: str = "", reason: str = "") -> dict[str, str]:
    out = {"status": status, "date": date, "url": url}
    if reason:
        out["reason"] = reason
    return out


def _item_date(item: dict[str, Any]) -> str:
    return str(item.get("createdDateTime") or item.get("lastModifiedDateTime") or "")


def _earliest(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    dated = sorted((i for i in items if _item_date(i)), key=_item_date)
    return dated[0] if dated else (items[0] if items else None)


def clients_docs_paths(ctx: Context) -> list[str]:
    leaf = f"Client's-Docs-{ctx.surname}"
    return [step_statement.kind_path(ctx, "clients_docs", leaf)]


class FolderNotFound(Exception):
    pass


def _find_intro(ctx: Context) -> dict[str, Any] | None:
    intros: list[dict[str, Any]] = []
    forms: list[dict[str, Any]] = []
    readable = 0
    for path in (ctx.folder_path, step_statement.prelim_path(ctx)):
        items = step_statement._list(ctx, path)
        if items is None:
            continue
        readable += 1
        files = [i for i in items if "file" in i]
        intros += [i for i in files if INTRO_NAME_RE.match(str(i.get("name") or ""))]
        forms += [i for i in files if NEW_CLIENT_FORM_RE.search(str(i.get("name") or ""))]
    if not readable:
        raise FolderNotFound(ctx.folder_path)
    return _earliest(intros) or _earliest(forms)


def _find_ws(ctx: Context) -> dict[str, Any] | None:
    from onboarding.pipeline import court_common

    wanted = set(court_common.finished_name_aliases(court_common.signed_ws_name(ctx)))
    hits: list[dict[str, Any]] = []
    for path in clients_docs_paths(ctx):
        items = step_statement._list(ctx, path)
        if items is None:
            continue
        hits += [
            i for i in items
            if "file" in i and str(i.get("name") or "").lower() in wanted and court_common.is_signed_pdf_at(ctx, path, i)
        ]
    return _earliest(hits)


_FINDERS: dict[str, Callable[[Context], dict[str, Any] | None]] = {"initial_ws": _find_ws, "intro": _find_intro}


def _prefetch(ctx: Context, names: list[str]) -> None:
    prelim = step_statement.prelim_path(ctx)
    top: list[str] = []
    if "initial_ws" in names:
        top += clients_docs_paths(ctx)
    if "intro" in names:
        top += [ctx.folder_path, prelim]
    top = list(dict.fromkeys(top))
    if not top:
        return

    def list_quietly(path: str) -> list[dict[str, Any]]:
        try:
            return step_statement._list(ctx, path) or []
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=min(6, len(top))) as pool:
        list(pool.map(list_quietly, top))


def _read(name: str, ctx: Context) -> tuple[dict[str, str], dict[str, Any] | None]:
    import graph_files

    try:
        item = _FINDERS[name](ctx)
        if item is None:
            return marker("missing"), None
        link = graph_files.short_link_for_item(item, access_token=ctx.token())
        return marker("received", _item_date(item), link), item
    except FolderNotFound:
        return marker("unsearchable", reason=FOLDER_NOT_FOUND), None
    except Exception:
        return marker("unknown"), None


def initial_ws(ctx: Context) -> dict[str, str]:
    return _read("initial_ws", ctx)[0]


def intro(ctx: Context) -> dict[str, str]:
    return _read("intro", ctx)[0]



def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _stored(matter_id: str, name: str, db_path: Any) -> dict[str, str] | None:
    with ops_db.connect(db_path) as conn:
        row = conn.execute(
            "SELECT item_id, drive_id, web_url, date, checked_utc FROM matter_markers WHERE matter_id = ? AND marker = ?",
            (matter_id, _STORE_KEY.get(name, name)),
        ).fetchone()
    return None if row is None else {"item_id": row[0], "drive_id": row[1], "web_url": row[2], "date": row[3], "checked_utc": row[4]}


def record_filed(
    matter_id: str, name: str, item: dict[str, Any] | None, url: str = "", *, db_path: Any = None, signed_at: str = ""
) -> bool:
    key = str(matter_id or "").strip()
    if not key or name not in NAMES:
        return False
    item = dict(item or {})
    view = marker("received", str(signed_at or "").strip() or _item_date(item) or _now(), url if str(url or "").startswith("https://") else "")
    _remember(key, name, view, item, db_path, need_item=False)
    forget_cached(key)
    return True


def _remember(matter_id: str, name: str, view: dict[str, str], item: dict[str, Any], db_path: Any, *, need_item: bool = True) -> None:
    drive_id = str((item.get("parentReference") or {}).get("driveId") or "")
    item_id = str(item.get("id") or "")
    if not item_id and need_item:
        return
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO matter_markers (matter_id, marker, item_id, drive_id, web_url, date, checked_utc) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(matter_id, marker) DO UPDATE SET "
            "item_id = excluded.item_id, drive_id = excluded.drive_id, web_url = excluded.web_url, "
            "date = excluded.date, checked_utc = excluded.checked_utc",
            (matter_id, _STORE_KEY.get(name, name), item_id, drive_id, view["url"], view["date"], _now()),
        )


REFERRAL_MISSING_KEY = "referral_missing"


_UNSEARCHABLE_KEYS = {NO_FOLDER: "referral_no_folder", FOLDER_NOT_FOUND: "referral_folder_not_found"}


def _note_referral_check(matter_id: str, intro: dict[str, str] | None, db_path: Any) -> None:
    status = (intro or {}).get("status")
    if status not in ("missing", "received", "unsearchable"):
        return
    keep = None
    if status == "missing":
        keep = REFERRAL_MISSING_KEY
    elif status == "unsearchable":
        keep = _UNSEARCHABLE_KEYS.get(str((intro or {}).get("reason") or ""))
    every = (REFERRAL_MISSING_KEY, *_UNSEARCHABLE_KEYS.values())
    with ops_db.connect(db_path) as conn:
        for key in every:
            if key != keep:
                conn.execute("DELETE FROM matter_markers WHERE matter_id = ? AND marker = ?", (matter_id, key))
        if keep:
            conn.execute(
                "INSERT INTO matter_markers (matter_id, marker, item_id, drive_id, web_url, date, checked_utc) "
                "VALUES (?, ?, '', '', '', '', ?) ON CONFLICT(matter_id, marker) DO UPDATE SET checked_utc = excluded.checked_utc",
                (matter_id, keep, _now()),
            )


def unsearchable_reason(matter_id: str, db_path: Any = None) -> str:
    with ops_db.connect(db_path) as conn:
        for reason, key in _UNSEARCHABLE_KEYS.items():
            if conn.execute("SELECT 1 FROM matter_markers WHERE matter_id = ? AND marker = ?", (str(matter_id), key)).fetchone():
                return reason
    return ""


def matters_unsearchable(reason: str, db_path: Any = None) -> list[str]:
    key = _UNSEARCHABLE_KEYS[reason]
    with ops_db.connect(db_path) as conn:
        rows = conn.execute("SELECT matter_id FROM matter_markers WHERE marker = ? ORDER BY matter_id", (key,)).fetchall()
    return [str(r[0]) for r in rows]


def matters_without_referral(db_path: Any = None) -> list[str]:
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT m.matter_id FROM matter_markers m WHERE m.marker = ? AND NOT EXISTS ("
            "SELECT 1 FROM matter_markers i WHERE i.matter_id = m.matter_id AND i.marker = ?) ORDER BY m.matter_id",
            (REFERRAL_MISSING_KEY, _STORE_KEY.get("intro", "intro")),
        ).fetchall()
    return [str(r[0]) for r in rows]


def _forget(matter_id: str, name: str, db_path: Any) -> None:
    with ops_db.connect(db_path) as conn:
        conn.execute("DELETE FROM matter_markers WHERE matter_id = ? AND marker = ?", (matter_id, _STORE_KEY.get(name, name)))


def _touch(matter_id: str, name: str, db_path: Any) -> None:
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "UPDATE matter_markers SET checked_utc = ? WHERE matter_id = ? AND marker = ?",
            (_now(), matter_id, _STORE_KEY.get(name, name)),
        )


def _due_for_check(row: dict[str, str]) -> bool:
    try:
        checked = dt.datetime.fromisoformat(row["checked_utc"].replace("Z", "+00:00"))
    except ValueError:
        return True
    return dt.datetime.now(dt.timezone.utc) - checked >= STORE_RECHECK


def _item_gone(row: dict[str, str]) -> bool:
    import graph_files

    if not row["drive_id"]:
        return False
    try:
        graph_files.graph_json(
            f"{graph_files.GRAPH}/drives/{row['drive_id']}/items/{row['item_id']}?$select=id", graph_files.token()
        )
        return False
    except urllib.error.HTTPError as exc:
        return exc.code == 404
    except Exception:
        return False


def stored_link(matter_id: str, name: str = "intro", *, db_path: Any = None) -> str:
    key = str(matter_id or "").strip()
    if not key or name not in NAMES:
        return ""
    row = _stored(key, name, db_path)
    url = str((row or {}).get("web_url") or "")
    return url if url.startswith("https://") else ""


def on_record(matter_id: str, name: str, *, db_path: Any = None) -> bool:
    key = str(matter_id or "").strip()
    return bool(key and name in NAMES and _stored(key, name, db_path))


def forget_cached(matter_id: str | None = None) -> None:
    if matter_id is None:
        _CACHE.clear()
    else:
        _CACHE.pop(str(matter_id), None)


def stored_view(matter_id: str, *, db_path: str | Path | None = None) -> dict[str, Any]:
    from onboarding.pipeline import marker_sweep

    key = str(matter_id or "").strip()
    out: dict[str, Any] = {"matter_id": key}
    searched = marker_sweep.searched(key, db_path)
    unsearchable = unsearchable_reason(key, db_path)
    for name in NAMES:
        row = _stored(key, name, db_path)
        if row:
            url = row["web_url"] if str(row["web_url"]).startswith("https://") else ""
            out[name] = marker("received", row["date"], url)
        elif name not in _FINDERS:
            out[name] = marker("missing")
        elif unsearchable:
            out[name] = marker("unsearchable", reason=unsearchable)
        elif searched or (name == "intro" and _stored(key, REFERRAL_MISSING_KEY, db_path)):
            out[name] = marker("missing")
        else:
            out[name] = marker("pending")
    return out


def markers(matter_id: str, *, ctx: Context | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    key = str(matter_id)
    hit = _CACHE.get(key)
    reusable = ctx is None
    if hit and reusable and time.monotonic() - hit[0] < MARKERS_TTL_SECONDS:
        return hit[1]
    out: dict[str, Any] = {"matter_id": key}
    pending: list[str] = []
    linkless: dict[str, dict[str, str]] = {}
    for name in NAMES:
        row = _stored(key, name, db_path)
        if row and name in _FINDERS and not str(row["web_url"]).startswith("https://"):
            linkless[name] = marker("received", row["date"])
            row = None
        if row and _due_for_check(row):
            if _item_gone(row):
                _forget(key, name, db_path)
                row = None
            else:
                _touch(key, name, db_path)
        if row:
            out[name] = marker("received", row["date"], row["web_url"])
        elif name in _FINDERS:
            pending.append(name)
        else:
            out[name] = marker("missing")
    if pending:
        ctx = ctx or load_context(matter_id)
        out["matter_id"] = ctx.matter_id
        if not ctx.folder_path or not ctx.surname:
            for name in pending:
                out[name] = linkless.get(name) or marker("unsearchable", reason=NO_FOLDER)
        else:
            _prefetch(ctx, pending)
            with ThreadPoolExecutor(max_workers=3) as pool:
                results = list(pool.map(lambda name: _read(name, ctx), pending))
            for name, (view, item) in zip(pending, results):
                out[name] = view if view["status"] == "received" else linkless.get(name, view)
                if view["status"] == "received" and item is not None:
                    _remember(key, name, view, item, db_path)
    _note_referral_check(key, out.get("intro"), db_path)
    if reusable and all(out[name]["status"] != "unknown" for name in NAMES):
        _CACHE[key] = (time.monotonic(), out)
    return out



_WS_CANDIDATE_RE = re.compile(r"(?i)^ws\d*\b.*\.pdf$")


def _clients_docs_folders(ctx: Context) -> list[str]:
    import graph_files

    found = list(clients_docs_paths(ctx))
    for path in list(found):
        parent = path.rsplit("/", 1)[0]
        try:
            siblings = step_statement._list(ctx, parent) or []
        except Exception:
            continue
        for item in siblings:
            name = str(item.get("name") or "")
            if "folder" in item and graph_files.folder_kind(name).kind == "clients_docs" and f"{parent}/{name}" not in found:
                found.append(f"{parent}/{name}")
    return found


def ws_candidates(matter_id: str) -> list[dict[str, Any]]:
    from onboarding.pipeline import court_common

    ctx = load_context(str(matter_id))
    out: list[dict[str, Any]] = []
    for path in _clients_docs_folders(ctx):
        for item in step_statement._list(ctx, path) or []:
            name = str(item.get("name") or "")
            if "file" not in item or not _WS_CANDIDATE_RE.match(name):
                continue
            try:
                signed = bool(court_common.is_signed_pdf_at(ctx, path, item))
            except Exception:
                signed = False
            out.append({"item_id": str(item.get("id") or ""), "name": name, "modified": str(item.get("lastModifiedDateTime") or ""),
                        "signed": signed, "_item": item})
    out.sort(key=lambda r: r["modified"], reverse=True)
    return out


def record_ws_by_hand(matter_id: str, item_id: str, by: str, *, db_path: Any = None) -> dict[str, Any]:
    import graph_files

    chosen = next((r for r in ws_candidates(matter_id) if r["item_id"] and r["item_id"] == str(item_id)), None)
    if chosen is None:
        raise LookupError("That file is not a WS PDF in the client's Client's Docs folder.")
    item = chosen["_item"]
    try:
        url = graph_files.short_link_for_item(item, access_token=graph_files.token())
    except Exception:
        url = ""
    record_filed(str(matter_id), "initial_ws", item, url, db_path=db_path)
    try:
        from onboarding import pipeline as pl

        pl.log_event(str(matter_id), "ws_sign", "info", f"Signed statement recorded by hand: {chosen['name']}"
                     f"{'' if chosen['signed'] else ' (it does not read as signed; recorded on the person' + chr(39) + 's word)'}.",
                     by or "CRM", pl.get_mode(db_path=db_path), db_path=db_path)
    except Exception:
        pass
    return {"recorded": True, "name": chosen["name"], "signed": chosen["signed"]}
