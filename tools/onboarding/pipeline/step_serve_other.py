from __future__ import annotations

import sqlite3
import re
from typing import Any

from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, NOT_NEEDED, Context, result, step_ref
from onboarding.pipeline import court_common as cc

STEP = "serve_other"
TEMPLATE = "order-to-third-party.eml"
KINDS = ("law firm", "hospital", "school", "other")
_EMAIL_RE = re.compile(r"^[^@\s<>\"']+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def instance(row: dict[str, Any]) -> str:
    return f"recipient:{row['recipient_id']}"


def recipients(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    import ops_db

    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT recipient_id, kind, name, email, added_by, added_utc FROM pipeline_service_recipients "
            "WHERE matter_id = ? ORDER BY recipient_id",
            (ctx.matter_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def add_recipient(ctx: Context, kind: str, name: str, email: str, by: str, *, db_path: Any = None) -> str:
    import ops_db

    kind = " ".join(str(kind or "").lower().split())
    name = " ".join(str(name or "").split())[:120]
    email = str(email or "").strip().lower()
    if kind not in KINDS:
        raise ValueError("Say who they are: " + ", ".join(KINDS) + ".")
    if not name:
        raise ValueError("Give the recipient's name.")
    if not _EMAIL_RE.match(email):
        raise ValueError("That email address does not look right.")
    if any(r["email"] == email for r in recipients(ctx, db_path=db_path)):
        raise ValueError("That recipient is already added.")
    try:
        with ops_db.connect(db_path) as conn:
            conn.execute(
                "INSERT INTO pipeline_service_recipients (matter_id, kind, name, email, added_by, added_utc) VALUES (?, ?, ?, ?, ?, ?)",
                (ctx.matter_id, kind, name, email, str(by)[:80], ops_db.utc_now_z()),
            )
            conn.commit()
    except sqlite3.IntegrityError as exc:
        raise ValueError("That recipient is already added.") from exc
    return f"{name} ({kind}, {email})"


def pending(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    done = cc.handled(ctx, STEP, db_path=db_path)
    return [r for r in recipients(ctx, db_path=db_path) if instance(r) not in done]


SUBJECT_MARK = "Court Papers for Service"


def unsent(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    newest = {e["instance"]: e["status"] for e in cc.handled_events(ctx, STEP, db_path=db_path)}
    drafted = [r for r in recipients(ctx, db_path=db_path) if newest.get(instance(r)) == "ok"]
    forms = cc.case_name_forms(ctx)
    return [r for r in drafted if not cc.sent_matching(ctx, forms, subject_has=SUBJECT_MARK, to=r["email"])]


def pending_instances(ctx: Context, *, db_path: Any = None) -> list[str]:
    return [instance(r) for r in pending(ctx, db_path=db_path) + unsent(ctx, db_path=db_path)]


def status(ctx: Context) -> dict[str, Any]:
    added = recipients(ctx)
    if not added:
        return result(
            NOT_NEEDED,
            "Not needed: nobody else is to be served. Add a law firm, hospital or school only if one is, and this step drafts their email.",
            can_run=False,
            actor="",
            idle=True,
        )
    waiting = pending(ctx)
    if not waiting:
        to_send = unsent(ctx)
        if to_send:
            return result(
                "attention",
                f"Service email drafted for {', '.join(r['name'] for r in to_send)}. Review it in Drafts and send it.",
                ["Done once it is in the sent folder, or mark it done."],
                can_run=False,
                actor=ACTOR_YOU,
                idle=True,
            )
        return result("done", f"Sent to {len(added)} recipient(s).", [r["name"] for r in added], can_run=False)
    from onboarding.pipeline import step_serve

    if not step_serve.court_reply_filed(ctx):
        return result("blocked", f"Waiting for the court's reply to be filed ({step_ref('court_reply')}).", can_run=False, actor=ACTOR_FLOW)
    _paths, missing = cc.served_documents(ctx)
    if missing:
        return result("blocked", "Waiting for: " + "; ".join(missing) + ".", can_run=False, actor=ACTOR_YOU)
    nxt = waiting[0]
    return result(
        "todo",
        f"Ready to draft the service email to {nxt['name']} ({nxt['kind']}).",
        [f"{len(waiting)} recipient(s) waiting.", "A C8 form is never attached. Nothing is sent."],
        can_run=True,
        run_label="Draft service email",
        actor=ACTOR_FLOW,
    )


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    from documents.placeholder_check import PlaceholderInDraft
    from onboarding.pipeline import step_serve

    waiting = pending(ctx)
    if not waiting:
        return {"ok": False, "summary": "No recipient is waiting. Add one first."}
    if not step_serve.court_reply_filed(ctx):
        return {"ok": False, "summary": f"Nothing was drafted: the court's reply is not filed yet ({step_ref('court_reply')})."}
    if not cc.case_name(ctx):
        return {"ok": False, "summary": "Nothing was drafted: the respondent is not recorded on the matter."}
    paths, missing = cc.served_documents(ctx)
    if missing:
        return {"ok": False, "summary": "Nothing was drafted: waiting for " + "; ".join(missing) + "."}
    row = waiting[0]
    names = [p.rsplit("/", 1)[-1] for p in paths]
    files = [(name, cc.download(path)) for name, path in zip(names, paths)]
    refused = cc.wrong_prelim_papers(ctx, paths, [data for _n, data in files])
    if refused:
        return {"ok": False, "summary": ("Nothing was drafted: " + "; ".join(refused) + ".")[:300]}
    files, held_back = cc.keep_c8_details_back(ctx, files)
    subject, body, gaps = step_serve.build(ctx, to=row["email"], names=[name for name, _d in files], template=TEMPLATE)
    try:
        cc.make_draft(ctx, subject=subject, html_body=body, to=[row["email"]], files=files, source="caseflow-serve-other")
    except PlaceholderInDraft as exc:
        return {"ok": False, "summary": cc.placeholder_refusal(exc)}
    tail = f" Add before sending: {', '.join(gaps)}." if gaps else ""
    return {
        "ok": True,
        "summary": f"Service email to {row['name']} drafted with {len(files)} documents. Find it in Drafts, marked AI DRAFTED. Nothing was sent.{tail}{' ' + held_back if held_back else ''}"[:500],
        "instance": instance(row),
    }
