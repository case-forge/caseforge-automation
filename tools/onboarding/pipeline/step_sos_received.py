from __future__ import annotations

from typing import Any

from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, NOT_NEEDED, Context, result, step_ref
from onboarding.pipeline import court_common as cc

STEP = "sos_received"
KIND = "sos"


def instance(trigger: dict[str, Any]) -> str:
    return f"{KIND}:{trigger['trigger_id']}"


def pending(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    done = cc.handled(ctx, STEP, db_path=db_path)
    return [t for t in cc.triggers(ctx, KIND, db_path=db_path) if instance(t) not in done]


def pending_instances(ctx: Context, *, db_path: Any = None) -> list[str]:
    return [instance(t) for t in pending(ctx, db_path=db_path)]


def counsel_note(ctx: Context) -> str:
    from onboarding.pipeline import hearings as hh

    try:
        booked = [h for h in hh.upcoming(ctx) if hh.counsel_booked(h)]
    except Exception:
        return ""
    if booked:
        return f"Counsel is booked for the hearing on {hh.long_date(booked[0])}: a further brief is needed with this statement of service."
    return f"Counsel is not booked yet: this statement of service also goes into the hearing bundle ({step_ref('bundle')})."


def status(ctx: Context) -> dict[str, Any]:
    waiting = pending(ctx)
    filed = cc.handled(ctx, STEP)
    if not waiting:
        if filed:
            return result("done", f"{len(filed)} statement(s) of service filed.", ["A further statement is filed here when it comes."], can_run=False)
        return result(NOT_NEEDED, "Not needed yet: no statement of service has come.", can_run=False, actor="", idle=True)
    note = counsel_note(ctx)
    if not cc.court_orders_folder(ctx):
        return result(
            "attention",
            f"A statement of service has come, but there is no Court-Orders folder for {ctx.surname} to file it in.",
            [f"Make the folders ({step_ref('folder')}), then file it.", *([note] if note else [])],
            can_run=False,
            actor=ACTOR_YOU,
        )
    detail = [f"{len(waiting)} waiting; each is filed on its own and then emailed to court ({step_ref('sos_to_court')})."]
    if note:
        detail.append(note)
    return result("todo", "A statement of service has come. Ready to file it.", detail, can_run=True, run_label="File statement of service", actor=ACTOR_FLOW)


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    import graph_files

    waiting = pending(ctx)
    if not waiting:
        return {"ok": False, "summary": "No statement of service is waiting to be filed."}
    folder = cc.court_orders_folder(ctx)
    if not folder:
        return {"ok": False, "summary": f"There is no Court-Orders folder for {ctx.surname}. Nothing was filed."}
    trigger = waiting[0]
    n = cc.ordinal(cc.triggers(ctx, KIND, include_consumed=True), trigger["trigger_id"])
    client = cc.mail_client()
    message = cc.trigger_message(client, trigger)
    try:
        saved = cc.file_message(ctx, client, str(message["id"]), folder, f"SOS {n}", ctx.token())
    except graph_files.GraphFileSafetyError:
        return {"ok": False, "summary": cc.GUARD_REFUSED}
    where = folder.rsplit("/", 1)[-1]
    head = f"Filed statement of service {n} in {where}: " + ", ".join(saved) if saved else f"Statement of service {n} was already filed in {where}"
    return {"ok": True, "summary": f"{head}. Nothing was sent."[:300], "instance": instance(trigger)}
