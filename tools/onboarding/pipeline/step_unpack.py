from __future__ import annotations

import contextlib
import os
import posixpath
import re
import tempfile
import urllib.error
import zipfile
from pathlib import Path
from typing import Any

from onboarding.pipeline import FOLDER_STEP, Context, active_events, result

MAX_MEMBERS = 500
MAX_TOTAL_BYTES = 600 * 1024 * 1024
_JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}


def prelim_name(ctx: Context) -> str:
    from onboarding.pipeline import step_statement

    return step_statement.prelim_path(ctx).rsplit("/", 1)[-1]


def _children(ctx: Context, path: str) -> list[dict[str, Any]]:
    import graph_files

    items = ctx.cached(f"children:{path}", lambda: graph_files.list_children(path, access_token=ctx.token()).get("value", []))
    if items is None:
        raise urllib.error.HTTPError(path, 404, "Not Found", None, None)
    return items


def find_zips(ctx: Context) -> list[dict[str, Any]]:
    found = []
    for where, path in (("matter folder", ctx.folder_path), ("Preliminary Docs", f"{ctx.folder_path}/{prelim_name(ctx)}")):
        try:
            items = _children(ctx, path)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            raise
        for item in items:
            if "file" in item and str(item.get("name") or "").lower().endswith(".zip"):
                found.append({"name": item["name"], "id": item["id"], "size": int(item.get("size") or 0), "where": where, "path": f"{path}/{item['name']}"})
    return found


UNPACK_LOG_PREFIX = "Unpack: "


def logged_unpack(event: dict[str, Any]) -> bool:
    summary = str(event.get("summary") or "")
    if event.get("step") != FOLDER_STEP:
        return False
    if event.get("status") == "info":
        return summary.startswith(UNPACK_LOG_PREFIX)
    return event.get("status") == "ok" and bool(re.search(r"\bUnpack|\badded\b", summary))


def _already_unpacked(ctx: Context, zip_name: str) -> bool:
    return any(logged_unpack(e) and zip_name in e["summary"] for e in active_events(ctx.matter_id))


_INTRO_NAME_RE = re.compile(r"^intro\.([^/]+)\.pdf$", re.I)
_LOOSE_INTRO_NAME_RE = re.compile(r"^intro[\s._-]+([^/]+?)\s*\.pdf$", re.I)


def is_intro(item: dict[str, Any], surname: str = "", *, loose: bool = False) -> bool:
    if "file" not in item:
        return False
    found = (_LOOSE_INTRO_NAME_RE if loose else _INTRO_NAME_RE).match(str(item.get("name") or "").strip())
    return bool(found) and (not surname or found.group(1).strip().upper() == surname.strip().upper())


def _intro_in(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    for item in items:
        name = str(item.get("name") or "").lower()
        if "file" in item and name.startswith("intro") and name.endswith(".pdf"):
            return item
    return None


def find_intro(ctx: Context) -> dict[str, Any] | None:
    root = _intro_in(_children(ctx, ctx.folder_path))
    if root is not None:
        return root
    try:
        return _intro_in(_children(ctx, f"{ctx.folder_path}/{prelim_name(ctx)}"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def intro_missing_from_prelim(ctx: Context) -> dict[str, Any] | None:
    intro = _intro_in(_children(ctx, ctx.folder_path))
    if intro is None:
        return None
    have = {str(i.get("name") or "").lower() for i in _children(ctx, f"{ctx.folder_path}/{prelim_name(ctx)}")}
    return None if str(intro["name"]).lower() in have else intro


@contextlib.contextmanager
def _move_approved():
    before = os.environ.get("CASEFORGE_GRAPH_FILE_MOVE_APPROVED")
    os.environ["CASEFORGE_GRAPH_FILE_MOVE_APPROVED"] = "1"
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("CASEFORGE_GRAPH_FILE_MOVE_APPROVED", None)
        else:
            os.environ["CASEFORGE_GRAPH_FILE_MOVE_APPROVED"] = before


def move_into_prelim(ctx: Context, name: str, token: str) -> str:
    import graph_files

    lower = name.lower()
    if not (lower.endswith(".zip") or (lower.startswith("intro") and lower.endswith(".pdf"))):
        raise ValueError(f"the unpack sub-stage only moves the intro PDF and the zip, not {name!r}")
    from onboarding.pipeline.folder_guard import before_write

    before_write()
    have = {str(i.get("name") or "").lower() for i in _children(ctx, f"{ctx.folder_path}/{prelim_name(ctx)}")}
    if lower in have:
        return f"{name} left in the matter folder (Preliminary Docs already has one)"
    with _move_approved():
        graph_files.move_item(f"{ctx.folder_path}/{name}", f"{ctx.folder_path}/{prelim_name(ctx)}/{name}", token)
    return f"{name} moved into Preliminary Docs"


def copy_intro(ctx: Context, token: str) -> str:
    intro = intro_missing_from_prelim(ctx)
    if intro is None:
        return ""
    return move_into_prelim(ctx, str(intro["name"]), token)




def _is_laa_evidence(name: str) -> bool:
    from documents.finance_evidence import is_finance_evidence_name

    return is_finance_evidence_name(name)


SORT_RULES: tuple[tuple[str, str, Any], ...] = (("laa_evidence", "LAA-Evidence", _is_laa_evidence),)
SORT_REFUSED = "could not be sorted"


def _never_sorted(name: str) -> bool:
    lower = name.lower()
    return lower.endswith((".zip", ".doc", ".docx")) or (lower.startswith("intro") and lower.endswith(".pdf")) or lower.startswith("~$")


def _kind_path(ctx: Context, kind: str, base: str) -> str:
    from onboarding.pipeline import step_statement

    return step_statement.kind_path(ctx, kind, f"{base}-{ctx.surname}")


def _kind_folder(ctx: Context, kind: str, base: str) -> str:
    name = _kind_path(ctx, kind, base).rsplit("/", 1)[-1]
    have = {str(i.get("name") or "") for i in _children(ctx, ctx.folder_path) if "folder" in i}
    return name if name in have else ""


def sort_plan(ctx: Context) -> list[dict[str, Any]]:
    plan: list[dict[str, Any]] = []
    for item in _children(ctx, f"{ctx.folder_path}/{prelim_name(ctx)}"):
        name = str(item.get("name") or "")
        if "file" not in item or _never_sorted(name):
            continue
        for kind, base, rule in SORT_RULES:
            if not rule(name):
                continue
            folder = _kind_folder(ctx, kind, base)
            if not folder:
                plan.append({"name": name, "folder": f"{base}-{ctx.surname}", "move": False, "why": f"the client has no {base} folder"})
            else:
                taken = name.lower() in {str(i.get("name") or "").lower() for i in _children(ctx, f"{ctx.folder_path}/{folder}")}
                plan.append({"name": name, "folder": folder, "move": not taken, "why": f"{folder} already has a file of that name" if taken else ""})
            break
    return plan


def _held_lines(plan: list[dict[str, Any]]) -> list[str]:
    return [f"{p['name']} left in Preliminary Docs: {p['why']}" for p in plan if not p["move"]]


def _last_sort_refusal(ctx: Context) -> str:
    for e in active_events(ctx.matter_id):
        if e["step"] == FOLDER_STEP:
            return str(e["summary"]) if e["status"] == "failed" and SORT_REFUSED in str(e["summary"]) else ""
    return ""


def _forget_listings(ctx: Context) -> None:
    for key in [k for k in ctx._cache if k.startswith("children:")]:
        ctx._cache.pop(key, None)


def sort_prelim(ctx: Context, token: str) -> tuple[list[str], bool]:
    import graph_files

    from onboarding.pipeline import court_common as cc
    from onboarding.pipeline.folder_guard import before_write

    plan = sort_plan(ctx)
    lines = _held_lines(plan)
    moves = [p for p in plan if p["move"]]
    if not moves:
        return lines, True
    locked = cc.locked_folder(ctx)
    if locked:
        names = ", ".join(p["name"] for p in moves)
        return lines + [f"{names} {SORT_REFUSED}: this client's folder is set read-only on the assignment board (By folder: {locked}), so the files stay in Preliminary Docs"], False
    ok = True
    for p in moves:
        source = before_write(f"{ctx.folder_path}/{prelim_name(ctx)}/{p['name']}")
        target = before_write(f"{ctx.folder_path}/{p['folder']}/{p['name']}")
        try:
            with _move_approved():
                graph_files.move_item(source, target, token)
        except graph_files.GraphFileSafetyError:
            ok = False
            lines.append(f"{p['name']} {SORT_REFUSED}: the Graph guard refused the move into {p['folder']}, so it stays in Preliminary Docs")
            continue
        except urllib.error.HTTPError as exc:
            if exc.code != 409:
                raise
            lines.append(f"{p['name']} left in Preliminary Docs: {p['folder']} already has a file of that name")
            continue
        lines.append(f"{p['name']} moved into {p['folder']}")
    _forget_listings(ctx)
    return lines, ok


def status(ctx: Context) -> dict[str, Any]:
    prelim = f"{ctx.folder_path}/{prelim_name(ctx)}"
    try:
        _children(ctx, prelim)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return result("blocked", "There is no Preliminary Docs folder yet. Generate folders first.", can_run=False)
        raise
    zips = find_zips(ctx)
    intro = intro_missing_from_prelim(ctx)
    plan = sort_plan(ctx)
    to_sort = [p for p in plan if p["move"]]
    sort_detail = [f"{p['name']} to be moved into {p['folder']}" for p in to_sort] + _held_lines(plan)
    sort_phrase = f" {len(to_sort)} file(s) in Preliminary Docs to sort into their folders." if to_sort else ""
    refused = _last_sort_refusal(ctx) if to_sort else ""
    if refused:
        return result("attention", refused, sort_detail, can_run=True, run_label="Try sorting again")
    if not zips and intro is None and not to_sort:
        return result("done", "Nothing to unpack or sort, and the intro is in Preliminary Docs.", sort_detail, can_run=False)
    if not zips:
        if intro is None:
            return result("todo", sort_phrase.strip(), sort_detail, can_run=True, run_label=SORT_LABEL)
        detail = [f"{intro['name']} (in the matter folder)"] + sort_detail
        return result("todo", "The intro is not in Preliminary Docs yet." + sort_phrase, detail, can_run=True, run_label="Move intro into Preliminary Docs")
    detail = [f"{z['name']} ({z['size'] // 1024 // 1024} MB, in the {z['where']})" for z in zips]
    if intro is not None:
        detail.append(f"{intro['name']} to be moved into Preliminary Docs")
    detail += sort_detail
    waiting = _waiting_zips(ctx, zips)
    if not waiting and intro is not None:
        return result("todo", "The intro is not in Preliminary Docs yet." + sort_phrase, detail, can_run=True, run_label="Move intro into Preliminary Docs")
    if not waiting and to_sort:
        return result("todo", sort_phrase.strip(), detail, can_run=True, run_label=SORT_LABEL)
    if not waiting:
        return result("done", f"{len(zips)} zip file(s) already unpacked and sorted.", detail, can_run=True, run_label="Unpack again (adds only)")
    label = "Unpack the zip and move the intro" if intro is not None else "Unpack and sort"
    return result("todo", f"{len(waiting)} zip file(s) waiting to be unpacked." + sort_phrase, detail, can_run=True, run_label=label)


SORT_LABEL = "Sort the files into the client's folders"


def safe_member_path(name: str) -> str | None:
    clean = posixpath.normpath(str(name).replace("\\", "/")).lstrip("/")
    parts = [p for p in clean.split("/") if p]
    if not parts or clean.startswith("..") or ".." in parts or clean == ".":
        return None
    if any(p.lower() == "onedrive - example family law solicitors" for p in parts) or any(p.strip(".") == "" for p in parts):
        return None
    if parts[0] == "__MACOSX" or parts[-1].lower() in _JUNK_NAMES or parts[-1].startswith("._"):
        return None
    return "/".join(parts)


def finance_target(target: str) -> str:
    parent, _, name = target.rpartition("/")
    if not name.lower().startswith("preliminary-docs-"):
        return ""
    return f"{parent}/LAA-Evidence-{name[len('preliminary-docs-'):]}" if parent else f"LAA-Evidence-{name[len('preliminary-docs-'):]}"


def _assert_under(base: str, destination: str) -> None:
    from graph_files import normalise_onedrive_path

    root = normalise_onedrive_path(base).relative_path.casefold()
    resolved = normalise_onedrive_path(destination).relative_path.casefold()
    if not resolved.startswith(root + "/"):
        raise ValueError("zip member would leave its target folder")


def unpack_zip(zip_path: Path, target: str, *, upload, finance: str | None = None) -> dict[str, int]:
    counts = {"added": 0, "existing": 0, "skipped": 0}
    finance = finance_target(target) if finance is None else finance
    total = 0
    with zipfile.ZipFile(zip_path) as zf, tempfile.TemporaryDirectory() as tmp:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_MEMBERS:
            raise RuntimeError(f"the zip holds {len(infos)} files, over the limit of {MAX_MEMBERS}")
        for info in infos:
            rel = safe_member_path(info.filename)
            total += info.file_size
            if rel is None or info.flag_bits & 0x1 or total > MAX_TOTAL_BYTES:
                counts["skipped"] += 1
                continue
            local = Path(tmp) / "member"
            with zf.open(info) as src, open(local, "wb") as out:
                while chunk := src.read(1024 * 1024):
                    out.write(chunk)
            base = finance if finance and _is_laa_evidence(rel) else target
            _assert_under(base, f"{base}/{rel}")
            try:
                upload(local, f"{base}/{rel}")
                counts["added"] += 1
            except urllib.error.HTTPError as exc:
                if exc.code != 409:
                    raise
                counts["existing"] += 1
            local.unlink(missing_ok=True)
    return counts


HAND_UNPACKED_SHARE = 0.5


def _zip_files(ctx: Context, z: dict[str, Any]) -> list[str]:
    import graph_files

    def read() -> list[str]:
        try:
            token = ctx.token()
            graph_path = graph_files.normalise_onedrive_path(z["path"])
            drive_id = graph_files.drive_id_for(graph_path, token)
            data = graph_files.graph_bytes(graph_files.item_url(drive_id, graph_path.relative_path) + ":/content", token)
            with tempfile.TemporaryDirectory() as tmp:
                local = Path(tmp) / "in.zip"
                local.write_bytes(data)
                with zipfile.ZipFile(local) as zf:
                    rels = [safe_member_path(i.filename) for i in zf.infolist() if not i.is_dir()]
            return [r.rsplit("/", 1)[-1] for r in rels if r]
        except Exception:
            return []

    return ctx.cached(f"zip-files:{z['id']}", read)


def _names_under(ctx: Context, path: str, depth: int = 2) -> set[str]:
    try:
        items = _children(ctx, path)
    except urllib.error.HTTPError:
        return set()
    names = {str(i.get("name") or "").lower() for i in items if "file" in i}
    if depth > 1:
        for i in items:
            if "folder" in i:
                names |= _names_under(ctx, f"{path}/{i['name']}", depth - 1)
    return names


def unpacked_by_hand(ctx: Context, z: dict[str, Any]) -> bool:
    files = _zip_files(ctx, z)
    if not files:
        return False
    have: set[str] = set()
    for item in _children(ctx, ctx.folder_path):
        if "folder" in item:
            have |= _names_under(ctx, f"{ctx.folder_path}/{item['name']}")
    return sum(1 for f in files if f.lower() in have) >= max(1, int(len(files) * HAND_UNPACKED_SHARE))


def _waiting_zips(ctx: Context, zips: list[dict[str, Any]]) -> list[dict[str, Any]]:
    prelim = f"{ctx.folder_path}/{prelim_name(ctx)}"
    empty = not [i for i in _children(ctx, prelim) if not str(i.get("name", "")).lower().endswith(".zip")]
    return [z for z in zips if empty or not (_already_unpacked(ctx, z["name"]) or unpacked_by_hand(ctx, z))]


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    import graph_files

    from onboarding.pipeline.folder_guard import before_write as guarded

    target = f"{ctx.folder_path}/{prelim_name(ctx)}"
    zips = find_zips(ctx)
    waiting = _waiting_zips(ctx, zips)
    if not waiting and intro_missing_from_prelim(ctx) is None and not any(p["move"] for p in sort_plan(ctx)):
        waiting = zips
    token = graph_files.token()
    lines, ok = [], True
    copied = copy_intro(ctx, token)
    if copied:
        lines.append(copied)
    finance = _kind_path(ctx, "laa_evidence", "LAA-Evidence")
    for z in zips:
        if z not in waiting:
            if z["where"] == "matter folder":
                lines.append(move_into_prelim(ctx, z["name"], token))
            continue
        graph_path = graph_files.normalise_onedrive_path(guarded(z["path"]))
        drive_id = graph_files.drive_id_for(graph_path, token)
        data = graph_files.graph_bytes(graph_files.item_url(drive_id, graph_path.relative_path) + ":/content", token)
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "in.zip"
            local.write_bytes(data)
            try:
                c = unpack_zip(local, target, finance=finance, upload=lambda f, d: graph_files.upload(f, guarded(d), token, conflict_behavior="fail"))
            except (zipfile.BadZipFile, RuntimeError) as exc:
                ok = False
                lines.append(f"{z['name']}: {exc}")
                continue
        extra = f", {c['skipped']} skipped" if c["skipped"] else ""
        lines.append(f"{z['name']}: {c['added']} added, {c['existing']} already there{extra}")
        if z["where"] == "matter folder":
            lines.append(move_into_prelim(ctx, z["name"], token))
    _forget_listings(ctx)
    sorted_lines, sorted_ok = sort_prelim(ctx, token)
    lines += sorted_lines
    ok = ok and sorted_ok
    if not lines:
        return {"ok": True, "summary": "No zip file to unpack and nothing to sort."}
    if ok:
        from onboarding.pipeline import step_statement

        step_statement.read_c8_form(ctx)
    head = "Unpacked into Preliminary Docs and sorted. " if waiting else ""
    text = "; ".join(lines)
    return {"ok": ok, "summary": head + text[0].upper() + text[1:] + "."}

