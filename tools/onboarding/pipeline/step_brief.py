from __future__ import annotations

import io
import tempfile
import urllib.error
from pathlib import Path
from typing import Any

import re

from onboarding.pipeline import ACTOR_FLOW, Context, last_ok_event, result
from onboarding.pipeline.step_ccl import book_folder
from documents import doc_properties

FILE_PREFIX = "brief to counsel"
AUTO_VARIANTS = ("email",)


def counsel_folder(ctx: Context) -> str:
    import graph_files
    from folder_surname import folder_surname

    def read():
        try:
            listing = graph_files.list_children(ctx.folder_path, access_token=ctx.token())
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return ""
            raise
        names = [str(i.get("name") or "") for i in listing.get("value", []) if "folder" in i]
        found = graph_files.find_counsel_folder(names, [ctx.surname, folder_surname(ctx.client_name)])
        return f"{ctx.folder_path}/{found}" if found else ""

    return ctx.cached("counsel-folder", read)


def output_name(ctx: Context, hearing: dict[str, Any] | None = None) -> str:
    from onboarding.pipeline import hearings as hh

    date = f" - {hh.date_label(hearing)}" if hearing else ""
    return f"Brief to Counsel - DRAFT - {ctx.surname}{date}.docx"


def dated_hearings(ctx: Context) -> list[dict[str, Any]]:
    from onboarding.pipeline import hearings as hh

    return [h for h in hh.upcoming(ctx) if hh.date_of(h) is not None]


def _first_dated(ctx: Context) -> str:
    from onboarding.pipeline import hearings as hh

    dated = [h for h in hh.all_hearings(ctx) if hh.date_of(h) is not None]
    return hh.instance(dated[0]) if dated else ""


AUTO_OFF_SUMMARY = "automatic briefs are switched off. Press the button to draft one."


def switch_path() -> Path:
    import os

    override = os.environ.get("BRIEF_SWITCH_PATH", "").strip()
    return Path(override) if override else Path(__file__).resolve().parents[3] / "telemetry" / "brief-switch.json"


def auto_is_on() -> bool:
    import json

    try:
        state = json.loads(switch_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(state, dict) and state.get("on") is True


def auto_blocker(ctx: Context) -> str:
    from onboarding.pipeline import finished_papers

    if finished_papers.email_due(ctx, "brief"):
        return ""
    return "" if auto_is_on() else AUTO_OFF_SUMMARY


def _brief_for(ctx: Context, hearing: dict[str, Any], briefs: list[str]) -> str:
    from onboarding.pipeline import hearings as hh

    iso = str(hearing.get("hearing_date") or "")[:10]
    day = hh.date_of(hearing)
    forms = {iso, hh.date_label(hearing), f"{day:%y.%m.%d}", f"{day:%d.%m.%y}", f"{day:%d.%m.%Y}"} if day else {iso}
    dated = [b for b in briefs if any(f and f in b for f in forms)]
    if dated:
        return dated[0]
    undated = [b for b in briefs if not re.search(r"\d{2}[.-]\d{2}[.-]\d{2}|\d{1,2}-\d{1,2}\.\d{1,2}\.\d{2}", b)]
    return undated[0] if undated and hh.instance(hearing) == _first_dated(ctx) else ""


def pending(ctx: Context, briefs: list[str], *, db_path: Any = None) -> list[dict[str, Any]]:
    from onboarding.pipeline import court_common as cc
    from onboarding.pipeline import hearings as hh

    made = cc.handled(ctx, "brief", db_path=db_path)
    return [h for h in dated_hearings(ctx) if hh.instance(h) not in made and not _brief_for(ctx, h, briefs)]


def pending_instances(ctx: Context, *, db_path: Any = None) -> list[str]:
    from onboarding.pipeline import hearings as hh

    from onboarding.pipeline import finished_papers as fp

    return [hh.instance(h) for h in pending(ctx, _existing_briefs(ctx), db_path=db_path)] + [
        fp.emailed_key(h) for h in fp.email_due(ctx, "brief", db_path=db_path)
    ]


def _existing_briefs(ctx: Context) -> list[str]:
    import graph_files

    def read():
        found = list(_hearing_folder_briefs(ctx))
        path = counsel_folder(ctx)
        if not path:
            return found
        try:
            listing = graph_files.list_children(path, access_token=ctx.token())
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return found
            raise
        return found + [n for n in (str(i.get("name") or "") for i in listing.get("value", []) if "folder" not in i) if _is_brief(n) and n not in found]

    return ctx.cached("counsel-briefs", read)


def _is_brief(name: str) -> bool:
    return re.sub(r"[-_\s]+", " ", name.strip().lower()).startswith(FILE_PREFIX)


def _hearing_folder_briefs(ctx: Context) -> list[str]:
    from onboarding.pipeline import court_common as cc

    found: list[str] = []
    try:
        for folder in cc.folder_names(ctx):
            if cc.kind_of(folder).kind == "hearing":
                found += [n for n in cc.files_in(ctx, f"{ctx.folder_path}/{folder}") if _is_brief(n)]
    except Exception:
        return found
    return found


def docx_bytes(text: str) -> bytes:
    from docx import Document

    doc = Document()
    for line in text.splitlines():
        para = doc.add_paragraph()
        for i, chunk in enumerate(line.split("**")):
            if chunk:
                para.add_run(chunk).bold = i % 2 == 1
    out = io.BytesIO()
    doc_properties.stamp(doc, created=True)
    doc.save(out)
    return out.getvalue()


def _client(ctx: Context) -> tuple[str | None, Any, str]:
    folder, _code, why = ctx.cached("ccl-book-folder", lambda: book_folder(ctx))
    if folder is None:
        return None, None, why
    return ctx.client_name, folder, ""


def status(ctx: Context) -> dict[str, Any]:
    name, folder, why = _client(ctx)
    if name is None:
        return result(
            "blocked",
            "The brief is drafted from a matter folder the folder index agrees on, for a matter that is live and not billed.",
            [why],
            can_run=False,
        )
    from onboarding.pipeline import finished_papers as fp

    mail = fp.email_due(ctx, "brief")
    if mail:
        h = mail[0]
        _where_, finished = fp.finished_file(ctx, h, "brief")
        return result(
            "todo",
            f"{finished} is finished (DRAFT is out of its name). Ready to draft its email to counsel's clerks.",
            ["Made as an AI DRAFTED draft from the firm's sent precedent, with the finished file attached. Nothing is sent."],
            can_run=True,
            run_label="Draft the email",
            variants=[fp.EMAIL_VARIANT],
            actor=ACTOR_FLOW,
        )
    briefs = _existing_briefs(ctx)
    waiting = pending(ctx, briefs)
    if not waiting:
        made = last_ok_event(ctx.matter_id, "brief")
        if briefs or made:
            detail = [f"Briefs on file: {', '.join(briefs)}"] if briefs else []
            if made:
                detail.append(f"Made through this flow at {str(made.get('created_utc') or '')[:16].replace('T', ' ')} UTC.")
            return result("done", "A Brief to Counsel is there for every hearing with a date; none is made twice.", detail, can_run=False, idle=True)
        from onboarding.pipeline import hearings as hh

        missing = hh.no_hearing(ctx)
        lead = f"{missing} " if missing else ""
        return result("blocked", f"{lead}Waiting for a hearing with a date.", can_run=False, actor=ACTOR_FLOW, idle=True)

    from agents import ccl_pipeline as ai

    detail = [
        "Reads the court's orders on file, the referral and the signed witness statement, and drafts the brief in the owner's layout.",
        "Saved as a Word file in the hearing folder. Counsel is TBC until booked, and so is anything the papers do not give. Nothing is sent.",
    ]
    if not ai.find_signed_ws_file(name, access_token=ctx.token(), folder=folder):
        return result("blocked", f"Waiting for the client's signed witness statement in Client's-Docs-{ctx.surname}.", detail, can_run=False)
    from onboarding.pipeline import hearings as hh

    return result("todo", f"Ready to draft the brief for the hearing on {hh.long_date(waiting[0])}.", detail, can_run=True, run_label="Draft brief")


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    import graph_files
    from onboarding.pipeline import brief_front

    from onboarding.pipeline import finished_papers as fp

    if variant == fp.EMAIL:
        mail = fp.email_due(ctx, "brief")
        if not mail:
            return {"ok": False, "summary": "No finished paper is waiting for its email."}
        return fp.draft_email(ctx, mail[0], "brief")

    name, folder, why = _client(ctx)
    if name is None:
        return {"ok": False, "summary": f"No brief was made. {why}"}
    from onboarding.pipeline import hearings as hh

    briefs = _existing_briefs(ctx)
    waiting = pending(ctx, briefs)
    if not waiting:
        return {"ok": False, "summary": "A Brief to Counsel is already there for every hearing with a date. Nothing was made."}
    hearing = waiting[0]

    from onboarding.not_a_client_number import client_phone as _client_phone

    try:
        phone = _client_phone(ctx.matter_id)
    except Exception:
        phone = ""
    try:
        data = brief_front.make(ctx, name, folder, hearing, phone=phone)
    except brief_front.BriefError as exc:
        return {"ok": False, "summary": f"No brief was made: {exc}. Nothing was saved."}
    name = output_name(ctx, hearing)
    from onboarding.pipeline.folder_guard import before_write as guarded

    folder_path = hh.hearing_folder(ctx, hearing)
    if not folder_path:
        guarded()
        graph_files.create_folder(ctx.folder_path, hh.folder_name(ctx, hearing), ctx.token())
        folder_path = f"{ctx.folder_path}/{hh.folder_name(ctx, hearing)}"
    destination = f"{folder_path}/{name}"
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / name
        local.write_bytes(data)
        graph_files.upload(local, guarded(destination), access_token=ctx.token(), conflict_behavior="fail")
    no_number = "" if phone.strip() else " The client has no telephone number on record, so the brief gives none: add one to the client's record and to the brief by hand."
    return {
        "ok": True,
        "summary": f"Brief to Counsel for the hearing on {hh.long_date(hearing)} saved as {name} in {folder_path.rsplit('/', 1)[-1]}. Read it and fill the TBC details before it goes anywhere.{no_number}",
        "instance": hh.instance(hearing),
    }
