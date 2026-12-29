from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import os
import time
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any, Iterator

import ops_db

from onboarding import pipeline as _pl

ENV_SWITCH = "CASEFORGE_FOLDER_GUARD"


def enabled() -> bool:
    return os.environ.get(ENV_SWITCH, "on").strip().lower() != "off"


KEEP_CACHE_KEYS = ("graph-token", _pl.RUN_LINKS)
INFO = "info"
LIVE, GONE, UNKNOWN, BILLED = "live", "gone", "unknown", "billed"
EVENT_PREFIX = "Folder check: "
KEPT_NOTE = "Anything saved before this point stays as it is; running the step again skips it and adds only what is missing."


class FolderStop(_pl.PipelineError):

    def __init__(self, kind: str, message: str):
        super().__init__(EVENT_PREFIX + message)
        self.kind = kind


@dataclasses.dataclass(frozen=True)
class Probe:
    state: str
    path: str = ""
    item_id: str = ""
    drive_id: str = ""




def _norm(path: str) -> str:
    return ops_db.normalise_graph_path(path)


def _path_of(item: dict[str, Any]) -> str:
    import graph_files

    parent = str((item.get("parentReference") or {}).get("path") or "")
    relative = parent.split("root:", 1)[1] if "root:" in parent else ""
    path = _norm("/".join(p for p in (relative.strip("/"), str(item.get("name") or "")) if p))
    prefix = graph_files.DEFAULT_ONEDRIVE_ROOT_NAME + "/"
    return path[len(prefix):] if path.startswith(prefix) else path


def _probe_from(item: dict[str, Any], drive_id: str) -> Probe:
    if item.get("deleted") or item.get("folder") is None:
        return Probe(GONE)
    return Probe(
        LIVE,
        path=_path_of(item),
        item_id=str(item.get("id") or ""),
        drive_id=str((item.get("parentReference") or {}).get("driveId") or drive_id),
    )


def _failure(exc: Exception) -> Probe:
    code = getattr(exc, "code", None) if isinstance(exc, urllib.error.HTTPError) else None
    if code in (404, 410) or (code is None and ("404" in str(exc) or "itemNotFound" in str(exc))):
        return Probe(GONE)
    return Probe(UNKNOWN)


RETRY_DELAYS = (0.5, 1.5)


def _asked(read: Any, drive_id: str) -> Probe:
    probe = Probe(UNKNOWN)
    for delay in (*RETRY_DELAYS, None):
        try:
            return _probe_from(read(), drive_id)
        except Exception as exc:
            probe = _failure(exc)
        if probe.state != UNKNOWN or delay is None:
            break
        time.sleep(delay)
    return probe


def probe_item(drive_id: str, item_id: str) -> Probe:
    import graph_files

    url = f"{graph_files.GRAPH}/drives/{drive_id}/items/{item_id}?$select=id,name,parentReference,folder,deleted"
    return _asked(lambda: graph_files.graph_json(url, graph_files.token()), drive_id)


def probe_path(path: str) -> Probe:
    import graph_files

    return _asked(lambda: graph_files.metadata(path, graph_files.token()), "")


def recorded_ids(matter_id: str) -> tuple[str, str]:
    try:
        from clientdb_sql import find_matter_folder_locations

        row = (find_matter_folder_locations(matter_id=str(matter_id), limit=1) or [{}])[0]
    except Exception:
        return "", ""
    return str(row.get("matter_folder_id") or ""), str(row.get("drive_id") or "")


def same_name_folders(name: str) -> list[str]:
    import graph_files

    tok = graph_files.token()
    drive = graph_files.drive_id_for(graph_files.normalise_onedrive_path(_pl.LIVE_BASE), tok)
    query = urllib.parse.quote(name.replace("'", "''"), safe="")
    payload = graph_files.graph_json(f"{graph_files.GRAPH}/drives/{drive}/root/search(q='{query}')?$top=200", tok)
    return [
        _path_of(i)
        for i in payload.get("value", [])
        if i.get("folder") is not None and not i.get("deleted") and str(i.get("name") or "").lower() == name.lower()
    ]


def record_move(matter_id: str, old: str, new: str, item_id: str, drive_id: str) -> None:
    try:
        from vergil import client_edits

        client_edits.record_folder_move(matter_id=matter_id, old_path=old, new_path=new, edited_by="Case flow", note="Folder moved while a step was running")
    except Exception:
        pass
    try:
        ops_db.upsert_matter_onedrive_root(matter_id=matter_id, folder_item_id=item_id, drive_id=drive_id, folder_path=new, source="caseflow_folder_guard")
    except Exception:
        pass




_ACTIVE: contextvars.ContextVar["Guard | None"] = contextvars.ContextVar("caseflow_folder_guard", default=None)


class Guard:

    def __init__(self, ctx: "_pl.Context", step: str, *, by: str = "", mode: str = "manual", db_path: str | Path | None = None, allow_create: bool = False):
        self.ctx, self.step, self.by, self.mode, self.db_path = ctx, step, by or "Case flow", mode, db_path
        self.allow_create = allow_create
        self.item_id = ""
        self.drive_id = ""
        self.earlier: list[str] = []


    def begin(self) -> "Guard":
        ctx = self.ctx
        if not enabled() or not ctx.folder_path:
            return self
        item_id, drive_id = recorded_ids(ctx.matter_id)
        if item_id:
            self.item_id, self.drive_id = item_id, drive_id
            self._check(first=True)
            return self
        probe = probe_path(ctx.folder_path)
        if probe.state == LIVE:
            self.item_id, self.drive_id = probe.item_id, probe.drive_id
            return self
        if probe.state == UNKNOWN:
            raise FolderStop(UNKNOWN, "Graph could not say whether this client's folder is still there, so nothing was written. Run the step again shortly.")
        if self.allow_create and not self._name_hits():
            return self
        self._candidates_stop()
        return self

    def hold_created(self) -> None:
        if self.item_id or not enabled() or not self.ctx.folder_path:
            return
        probe = probe_path(self.ctx.folder_path)
        if probe.state != LIVE:
            raise FolderStop(UNKNOWN, "Graph could not confirm the folder that was just made, so nothing more was written. Run the step again shortly.")
        self.item_id, self.drive_id = probe.item_id, probe.drive_id

    def _name_hits(self) -> list[str]:
        name = self.ctx.folder_name
        try:
            return same_name_folders(name) if name else []
        except Exception as exc:
            raise FolderStop(UNKNOWN, "Graph could not say whether this client's folder is somewhere else, so nothing was written. Run the step again shortly.") from exc


    def check(self) -> None:
        if enabled() and self.item_id:
            self._check(first=False)

    def _check(self, *, first: bool) -> None:
        probe = probe_item(self._drive(), self.item_id)
        if probe.state == UNKNOWN:
            raise FolderStop(UNKNOWN, "Graph could not say whether this client's folder is still there, so nothing was written. Run the step again shortly.")
        if probe.state == GONE:
            raise FolderStop(GONE, "this client's folder is no longer there under the id it was recorded with (deleted, or replaced). Nothing was written and no new folder was made. A person must find the folder and record it.")
        self.drive_id = probe.drive_id or self.drive_id
        if _norm(probe.path).lower() != _norm(self.ctx.folder_path).lower():
            self._adopt(probe)

    def _drive(self) -> str:
        if not self.drive_id:
            import graph_files

            try:
                self.drive_id = graph_files.drive_id_for(graph_files.normalise_onedrive_path(self.ctx.folder_path), graph_files.token())
            except Exception as exc:
                raise FolderStop(UNKNOWN, "Graph could not say whether this client's folder is still there, so nothing was written. Run the step again shortly.") from exc
        return self.drive_id

    def _adopt(self, probe: Probe) -> None:
        ctx = self.ctx
        old = ctx.folder_path
        self.earlier.append(old)
        ctx.folder_path = probe.path
        for key in [k for k in ctx._cache if k not in KEEP_CACHE_KEYS and not str(k).startswith("__lock__:")]:
            ctx._cache.pop(key, None)
        record_move(ctx.matter_id, old, probe.path, self.item_id, self.drive_id)
        _pl.log_event(
            ctx.matter_id, self.step, INFO,
            f"Folder moved: now {ctx.book} / {ctx.folder_name}. Carried on there; the record follows.",
            self.by, self.mode, db_path=self.db_path,
        )

    def _candidates_stop(self) -> None:
        found = self._name_hits()
        if len(found) >= 2:
            raise FolderStop("ambiguous", f"the recorded folder is not at its path and {len(found)} folders carry this client's name. Nothing was written. A person must say which one is the matter's folder.")
        if len(found) == 1:
            raise FolderStop(GONE, "the recorded folder is not at its path and no id is on record for it; one folder carries the name but a name is not proof. Nothing was written. A person must confirm it.")
        raise FolderStop(GONE, "this client's folder is not at its recorded path and no id is on record for it. Nothing was written and no folder was made.")


    def rewrite(self, path: str) -> str:
        text = str(path or "")
        now = self.ctx.folder_path
        for old in reversed(self.earlier):
            if text.lower() == old.lower() or text.lower().startswith(old.lower() + "/"):
                return now + text[len(old):]
        return text


@contextlib.contextmanager
def guarded(ctx: "_pl.Context", step: str, *, by: str = "", mode: str = "manual", db_path: str | Path | None = None, allow_create: bool = False) -> Iterator[Guard]:
    guard = Guard(ctx, step, by=by, mode=mode, db_path=db_path, allow_create=allow_create).begin()
    token = _ACTIVE.set(guard)
    try:
        yield guard
    finally:
        _ACTIVE.reset(token)


def before_write(path: str = "") -> str:
    guard = _ACTIVE.get()
    if guard is None or not enabled():
        stop_if_billed(guard.ctx.matter_id if guard is not None else "", path, guard.ctx.folder_path if guard is not None else "")
        return path
    guard.check()
    rewritten = guard.rewrite(path)
    stop_if_billed(guard.ctx.matter_id, rewritten, guard.ctx.folder_path)
    return rewritten


def stop_if_billed(matter_id: str, *paths: str) -> None:
    from onboarding.pipeline import billed

    is_it, why = billed.is_billed(matter_id, *paths)
    if is_it:
        raise FolderStop(BILLED, billed.refusal(why))


def hold_created() -> None:
    guard = _ACTIVE.get()
    if guard is not None:
        guard.hold_created()


def active() -> "Guard | None":
    return _ACTIVE.get()
