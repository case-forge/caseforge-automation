from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, Context, events, result
from onboarding.pipeline import client_letters as cl
from onboarding.pipeline import court_common as cc
from onboarding.pipeline import hearings as hh
from onboarding.pipeline import letter_options

STEP = "closing_letter"

AUTO_OFF_SUMMARY = "automatic closing letters are switched off. Press the button to make one."

NO_OUTCOME_SUMMARY = (
    "No letter was made: no court document on file shows how the matter ended. "
    "File the court's last order in the client's folder, then press again."
)


def switch_path() -> Path:
    override = os.environ.get("CLOSING_LETTER_SWITCH_PATH", "").strip()
    return Path(override) if override else Path(__file__).resolve().parents[3] / "telemetry" / "closing-letter-switch.json"


def auto_is_on() -> bool:
    try:
        state = json.loads(switch_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(state, dict) and state.get("on") is True


def auto_blocker(ctx: Context) -> str:
    return "" if auto_is_on() else AUTO_OFF_SUMMARY


def letter_name(ctx: Context) -> str:
    return f"Client Care Letter - Closing - {ctx.surname}.docx"


def concluded(ctx: Context) -> str:
    from vergil.case_flow import _concluded, _matter_row

    try:
        row = _matter_row(str(ctx.matter_id)) or {}
    except Exception:
        return ""
    return _concluded(row, ctx.folder_path) or ""


def last_hearing(ctx: Context) -> dict[str, Any] | None:
    held = hh.past(ctx)
    return held[-1] if held else None


def _sources(ctx: Context) -> list[dict[str, Any]]:
    files = [f for f in cl.court_files_since(ctx, "0000-00-00") if not cl.our_own_paper(str(f.get("name") or ""))]
    return sorted([*files, *cl.hearing_records(ctx)], key=lambda f: str(f.get("lastModifiedDateTime") or ""))


def drafted(ctx: Context) -> bool:
    if letter_name(ctx).lower() in {n.lower() for n in [*cc.files_in(ctx, ctx.folder_path), *cl.lexcel_files(ctx)]}:
        return True
    return any(e["step"] == STEP and e["status"] == "ok" for e in events(ctx.matter_id, limit=1000))


def status(ctx: Context) -> dict[str, Any]:
    if drafted(ctx):
        return result("done", f"{letter_name(ctx)} is drafted. Review it and send it, then close the matter.", can_run=False)
    if not concluded(ctx):
        return result("blocked", "Waiting for the matter to be concluded (its folder moved into Concluded).", can_run=False, actor=ACTOR_FLOW)
    files = _sources(ctx)
    if not files:
        return result("attention", "The matter is concluded, but no court document is on file to report the final position from.", can_run=False, actor=ACTOR_YOU)
    if not ctx.address or not ctx.email:
        return result("attention", "The client's address and email are needed for the letter, and the matter does not give both.", can_run=False, actor=ACTOR_YOU)
    return result(
        "todo",
        "Ready to draft the closing client care letter.",
        [f"From {len(files)} court document(s) on file.", "Nothing is sent."],
        can_run=True,
        run_label="Draft closing letter",
        actor=ACTOR_FLOW,
    )


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    if variant == cl.REGENERATE:
        return run_on_request(ctx, variant=variant, by=by)
    if not drafted(ctx) and not concluded(ctx):
        return {"ok": False, "summary": "Nothing was drafted: the matter is not concluded (its folder is not in Concluded)."}
    return run_on_request(ctx, variant=variant, by=by)


def run_on_request(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    import graph_files

    regenerate = variant == cl.REGENERATE
    if drafted(ctx) and not regenerate:
        return {"ok": False, "summary": "The closing letter is already drafted. Nothing was made."}
    files = _sources(ctx)
    ctx, notes = cl.with_file_details(ctx)
    ctx, filled = cl.with_placeholders(ctx)
    notes = [*notes, *filled]
    h = last_hearing(ctx)
    about = f"LAST HEARING: {h.get('hearing_type') or 'hearing'} at {h.get('court') or 'court'} on {hh.long_date(h)}" if h else "No hearing is on the calendar."
    written = list(letter_options.current().narrative)
    paragraphs = written or (
        cl.draft_paragraphs(ctx, "closing", about=about, needed="the final position of every order applied for", files=files)
        if files
        else None
    )
    if paragraphs is None:
        return {"ok": False, "summary": NO_OUTCOME_SUMMARY}
    name = cl.regenerated_name(ctx, letter_name(ctx)) if regenerate else letter_name(ctx)
    on, anchor = cl.dated_for(ctx, "closing", hearing=hh.date_of(h) if h else None)
    data, errors = cl.make_letter(
        ctx, "closing", cl.letter_data(ctx, cc.order_phrase(cc.order_codes(ctx)), paragraphs, on=on), name, final_hearing_date=anchor, on=on
    )
    try:
        dest = f"{cl.lexcel_folder(ctx)}/{name}"
        saved = cc.upload_new(data, dest, ctx.token())
    except graph_files.GraphFileSafetyError:
        return {"ok": False, "summary": cc.GUARD_REFUSED}
    pdf = cl.save_pdf_beside(ctx, dest) if saved == "created" else ""
    cc.made_link(ctx, dest, "Open the letter in SharePoint")
    cc.alert(f"Case flow: the closing letter for matter {ctx.matter_id} is drafted in the client's Lexcel folder. Review it and send it.", ctx.matter_id)
    lint = f" Fix before sending: {'; '.join(errors)}." if errors else " The letter linted clean."
    head = "Drafted" if saved == "created" else "Already there:"
    return {"ok": True, "summary": f"{head} {name}. Nothing was sent.{pdf}{lint}{''.join(' ' + n for n in notes)}"[:400]}
