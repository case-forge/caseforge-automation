from __future__ import annotations

from typing import Any

import order_codes

from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, Context, result, step_ref
from onboarding.pipeline import court_common as cc

STEP = "court_reply"
KIND = "court_reply"


def instance(trigger: dict[str, Any]) -> str:
    return f"{KIND}:{trigger['trigger_id']}"


def pending(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    done = cc.handled(ctx, STEP, db_path=db_path)
    return [t for t in cc.triggers(ctx, KIND, db_path=db_path) if instance(t) not in done]


def pending_instances(ctx: Context, *, db_path: Any = None) -> list[str]:
    return [instance(t) for t in pending(ctx, db_path=db_path)]


def on_marked_done(ctx: Context, instances: list[str], *, db_path: Any = None) -> None:
    for item in instances:
        cc.consume(int(item.split(":", 1)[1]), db_path=db_path)


def orders_named(text: str) -> list[str]:
    return list(order_codes.codes_in_text(text))


def status(ctx: Context) -> dict[str, Any]:
    waiting = pending(ctx)
    if not waiting:
        if cc.triggers(ctx, KIND, include_consumed=True) or cc.handled(ctx, STEP):
            return result("done", "The court's reply is filed.", ["A further reply from the court is filed here when it comes."], can_run=False)
        return result("blocked", "Waiting for the court's reply.", can_run=False, actor=ACTOR_FLOW, idle=True)
    if not cc.court_orders_folder(ctx):
        return result(
            "attention",
            f"The court has replied, but there is no Court-Orders folder for {ctx.surname} to file it in.",
            [f"Make the folders ({step_ref('folder')}), then file it."],
            can_run=False,
            actor=ACTOR_YOU,
        )
    plan = ctx.cached(f"court-reply-plan:{waiting[0]['trigger_id']}", lambda: _plan_kept(ctx, waiting[0]))
    lines = _plan_lines(plan) if plan else ["Files the email as a PDF and the attachments that could be court documents (sealed order, notice of hearing)."]
    reply = (plan or {}).get("reply") or {}
    if reply.get("outcome") == "red" and not (plan and plan["rejection"]):
        return result(
            "attention",
            f"The court has replied ({len(waiting)} waiting) and sent something back: {reply['reason']}.",
            [*lines, "Nothing is replaced or sent. Mark the step done once dealt with."],
            can_run=True,
            run_label="File court's reply",
            actor=ACTOR_YOU,
        )
    if plan and plan["rejection"]:
        summary = f"The court has replied ({len(waiting)} waiting). It reads as a rejection, not an order."
    else:
        summary = f"The court has replied ({len(waiting)} waiting). Ready to file it in the Court-Orders folder."
    return result(
        "todo",
        summary,
        [*lines, "Nothing is replaced or sent."],
        can_run=True,
        run_label="File court's reply",
        actor=ACTOR_FLOW,
    )


def decide(ctx: Context, client: Any, trigger: dict[str, Any], *, with_matter_files: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    from agents import court_attachment_rules as rules

    message = dict(cc.trigger_message(client, trigger))
    message.setdefault("conversationId", str(trigger.get("conversation_id") or ""))
    items = cc.message_attachments(client, str(message["id"]))
    extra = cc.sent_to_court_hashes(ctx) if with_matter_files and items else set()
    return message, rules.decide_for_message(client, message, items, matter_id=ctx.matter_id, extra_sent_hashes=extra)


PLAN_TTL_SECONDS = 300.0
_PLAN_CACHE: dict[tuple[str, int, str], tuple[float, dict[str, Any]]] = {}


def _plan_kept(ctx: Context, trigger: dict[str, Any]) -> dict[str, Any] | None:
    import time

    import ops_db

    key = (str(ops_db.resolve_ops_db_path(None)), int(trigger["trigger_id"]), str(trigger.get("message_id") or ""))
    hit = _PLAN_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < PLAN_TTL_SECONDS:
        return hit[1]
    plan = _plan_or_none(ctx, trigger)
    if plan is None:
        return None
    kept = {k: v for k, v in plan.items() if k != "items"}
    if len(_PLAN_CACHE) > 200:
        _PLAN_CACHE.clear()
    _PLAN_CACHE[key] = (time.monotonic(), kept)
    return kept


def _plan_or_none(ctx: Context, trigger: dict[str, Any]) -> dict[str, Any] | None:
    try:
        return decide(ctx, cc.mail_client(), trigger, with_matter_files=False)[1]
    except Exception:
        return None


def _skip_words(decision: dict[str, Any]) -> str:
    from agents import court_attachment_rules as rules

    return "; ".join(f"{row['name']} ({rules.reason_words(row['reason'])})" for row in decision["attachments"] if row["action"] == rules.SKIP)


def _plan_lines(decision: dict[str, Any]) -> list[str]:
    keep = [row["name"] for row in decision["attachments"] if row["action"] == "save"]
    skip = _skip_words(decision)
    if decision["rejection"]:
        lines = ["Will file the email only, as a PDF, in the court correspondence folder. No attachment is saved and nothing goes in Court-Orders."]
    else:
        lines = ["Will file the email as a PDF" + (" and: " + ", ".join(keep) + "." if keep else ". There is no attachment to save.")]
    if skip:
        lines.append(f"Will not save: {skip}.")
    doubts = [f"{row['name']} ({row['flag'].replace('_', ' ')})" for row in decision["attachments"] if row["action"] == "save" and row.get("flag")]
    if doubts:
        lines.append("Saved for a person to check: " + "; ".join(doubts) + ".")
    return lines


def alert_red(matter_id: str, reason: str) -> dict[str, Any]:
    try:
        from monitoring import telegram_secretary_alert

        return dict(telegram_secretary_alert.send_secretary_alert(
            f"Case flow: the court's reply for matter {matter_id} sends something back ({reason}). "
            f"A person needs to deal with it ({step_ref(STEP)})."
        ) or {}) or {"sent": False}
    except Exception as exc:
        return {"sent": False, "reason": type(exc).__name__}


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    import graph_files

    from agents import court_attachment_rules as rules

    waiting = pending(ctx)
    if not waiting:
        return {"ok": False, "summary": "No court reply is waiting to be filed."}
    trigger = waiting[0]
    client = cc.mail_client()
    message, decision = decide(ctx, client, trigger, with_matter_files=True)
    rejection = bool(decision["rejection"])
    if rejection:
        folder = cc.court_correspondence_folder(ctx)
        if not folder:
            return {"ok": False, "summary": f"This reply is our papers sent back, not an order, and there is no court correspondence folder for {ctx.surname} to file it in. Nothing was filed."}
    else:
        folder = cc.court_orders_folder(ctx, prefer=orders_named(str(message.get("subject") or "")))
        if not folder:
            return {"ok": False, "summary": f"There is no Court-Orders folder for {ctx.surname}. Nothing was filed."}
    n = cc.ordinal(cc.triggers(ctx, KIND, include_consumed=True), trigger["trigger_id"])
    correspondence = cc.court_correspondence_folder(ctx)
    if not rejection and str((decision.get("reply") or {}).get("outcome") or "") == "waiting" and correspondence:
        folder = correspondence
    try:
        saved = cc.file_message(
            ctx, client, str(message["id"]), folder, f"Court reply {n}", ctx.token(),
            decision=decision, email_folder="" if rejection else correspondence, skip_identical=not rejection,
            email_filed=cc.printed_by_intake(str(message["id"])),
        )
    except graph_files.GraphFileSafetyError:
        return {"ok": False, "summary": cc.GUARD_REFUSED}
    where = folder.rsplit("/", 1)[-1]
    skip = _skip_words(decision)
    not_saved = f" Not saved: {skip}." if skip else ""
    doubts = "; ".join(f"{f['name']} ({f['flag'].replace('_', ' ')})" for f in rules.flagged(decision))
    not_saved += f" Check: {doubts}." if doubts else ""
    extra = {"skipped": rules.skipped(decision), "flagged": rules.flagged(decision), "rejection": decision["rejection_reason"]}
    cc.note_filing(trigger["trigger_id"], {"filed_in": where, **extra})
    reply = decision.get("reply") or {}
    outcome = str(reply.get("outcome") or "")
    if rejection or outcome == "red":
        alert_red(ctx.matter_id, str(reply.get("reason") or "the court sent the papers back"))
    if not rejection and outcome == "red":
        cc.set_aside(trigger["trigger_id"], f"court_red:{reply.get('reason', '')}")
        return {"ok": True, "summary": f"Filed the court's reply {n} in {where}: {', '.join(saved) or 'already there'}. It sends something back: {reply['reason']}. A person needs to act.{not_saved}", **extra, "reply": reply}
    if not rejection and outcome in ("waiting", "undecided"):
        cc.set_aside(trigger["trigger_id"], f"court_reply_no_substance:{outcome}")
        return {"ok": True, "summary": f"Filed the court's reply {n} in {where}. It is {'an acknowledgement' if outcome == 'waiting' else 'not placed by the rules'}; still waiting for the court's substance.{not_saved}", **extra, "reply": reply}
    if rejection:
        cc.set_aside(trigger["trigger_id"], f"court_rejection:{decision['rejection_reason']}")
        head = f"This reply from the court is a rejection, not an order. Filed the email in {where}" + ("" if saved else " (it was already there)")
        return {"ok": True, "summary": f"{head}; no attachment saved. Still waiting for the court's order.{not_saved}", **extra}
    cc.consume(trigger["trigger_id"])
    head = f"Filed the court's reply {n} in {where}: " + ", ".join(saved) if saved else f"The court's reply {n} was already filed in {where}"
    return {"ok": True, "summary": f"{head}.{not_saved} Nothing was sent.", "instance": instance(trigger), **extra, "reply": reply}



SCAN_PREFIX = "scan:"


def scan_instance(name: str) -> str:
    return f"{SCAN_PREFIX}{str(name or '').strip().lower()}"


def email_replies_filed(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    return [e for e in cc.handled_events(ctx, STEP, db_path=db_path) if not str(e.get("instance") or "").startswith(SCAN_PREFIX)]


def scanned_orders(ctx: Context, *, db_path: Any = None) -> set[str]:
    return {i[len(SCAN_PREFIX):] for i in cc.handled(ctx, STEP, db_path=db_path) if i.startswith(SCAN_PREFIX)}


def record_scanned(ctx: Context, path: str, by: str, *, confirm: bool = False, mode: str = "manual", db_path: Any = None) -> dict[str, Any]:
    from onboarding.pipeline import OUTSIDE_EVENT, log_event

    folder, _, name = str(path or "").rpartition("/")
    if not name or folder not in cc.court_orders_folders(ctx) or name not in cc.files_in(ctx, folder):
        return {"ok": False, "needs_confirm": False, "summary": "That file is not in the client's Court-Orders folder. File the scan there first."}
    occurrence = scan_instance(name)
    if name.lower() in scanned_orders(ctx, db_path=db_path):
        return {"ok": False, "needs_confirm": False, "summary": f"{name} is already recorded as the court's order. Nothing was changed.", "instance": occurrence}
    emailed = email_replies_filed(ctx, db_path=db_path)
    if emailed and not confirm:
        when = str(emailed[-1].get("created_utc") or "")[:10]
        return {
            "ok": False,
            "needs_confirm": True,
            "summary": f"The court's reply by email is already filed ({when}). Record {name} as well only if it is a different order.",
            "instance": occurrence,
        }
    where = folder.rsplit("/", 1)[-1]
    summary = f"Scanned order recorded by {by}: {name} in {where}. It counts as the court's reply; the steps after it read it from there. Nothing was sent."
    log_event(ctx.matter_id, STEP, OUTSIDE_EVENT, summary[:300], by, mode, db_path=db_path, instance=occurrence)
    return {"ok": True, "needs_confirm": False, "summary": summary, "instance": occurrence}
