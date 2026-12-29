from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from onboarding.pipeline import (
    ACTOR_FLOW,
    ACTOR_YOU,
    NOT_NEEDED,
    PipelineError,
    Context,
    forget_cached,
    forget_done,
    get_mode,
    log_event,
    result,
    step_claim,
    step_ref,
)
from onboarding.pipeline import amend, amend_attachment, amend_email_changes, amend_proofread, amend_verify, email_button, sent_watch, step_statement

import ops_db

STEP = "amend"
TEMPLATE = "amended-ws-to-client.eml"
SIGNING_TEMPLATE = "amended-ws-signing-to-client.eml"
SOURCE = "caseflow-amend"
FLAG_REASON = "Witness statement amended 3 or more times"
FLAG_FROM_ROUND = 3
PREPARED, SAVED, DRAFTED, DISCARDED = "prepared", "saved", "drafted", "discarded"
SENT = "sent"
MAIL_CLASS = sent_watch.CLASS_STATEMENT_TO_CLIENT
OPEN = (PREPARED, SAVED)
EMAIL_MAX = 60_000
QUESTIONS_FROM_ROUND = 2
ANSWERS_MAX = 5000
EDIT_MAX = 4000
EDIT_MAX_COUNT = 200
ANSWERS_PLACEHOLDER = (
    '<span style="background:yellow"><b>[Add your answers to the client\'s questions here before sending.]</b></span>'
)


def _sign_button(url: str, label: str = email_button.DEFAULT_LABEL) -> str:
    return email_button.button(url, label)


def _asked_block(asked: list[str]) -> str:
    marker = '<span style="background:yellow"><b>[Type our answer here before sending.]</b></span>'
    return "<br><br>".join(f'<b>You asked:</b> &ldquo;{html.escape(q)}&rdquo;<br>{marker}' for q in asked)


def backup_name(ctx: Context, round_no: int) -> str:
    return f"WS.{ctx.surname}.before-round{int(round_no)}.docx"




def rounds(matter_id: str, *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT round_id, round_no, status, email_text, review_json, prepared_by, prepared_utc, decided_by, decided_utc "
            "FROM pipeline_amend_rounds WHERE matter_id = ? ORDER BY round_id",
            (str(matter_id),),
        ).fetchall()
    out = []
    for r in rows:
        try:
            review = json.loads(r[4] or "{}")
        except ValueError:
            review = {}
        out.append({
            "round_id": r[0], "round": int(r[1]), "status": r[2], "email_text": r[3], "review": review if isinstance(review, dict) else {},
            "prepared_by": r[5], "prepared_utc": r[6], "decided_by": r[7], "decided_utc": r[8],
        })
    return out


def counted(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if r["status"] != DISCARDED]


def open_round(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((r for r in reversed(rows) if r["status"] in OPEN), None)


def earlier_rounds(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"round": r["round"], "items": r["review"].get("items") or [], "changed": r["review"].get("applied") or []}
        for r in counted(rows)
    ]


def _update(round_id: int, *, db_path: str | Path | None = None, **fields: Any) -> None:
    allowed = {"status", "review_json", "decided_by", "decided_utc"}
    keys = [k for k in fields if k in allowed]
    with ops_db.connect(db_path) as conn:
        conn.execute(
            f"UPDATE pipeline_amend_rounds SET {', '.join(f'{k} = ?' for k in keys)} WHERE round_id = ?",
            (*[fields[k] for k in keys], int(round_id)),
        )
        conn.commit()




def _ws_present(ctx: Context) -> bool | None:
    docs, _files = step_statement.docx_candidates(ctx)
    if docs is None:
        return None
    return any(d["name"].lower() == step_statement.output_name(ctx).lower() for d in docs)


def start_blocked(ctx: Context) -> str:
    from onboarding.pipeline import court_common as cc
    from onboarding.pipeline import markers

    locked = cc.locked_folder(ctx)
    if locked:
        return cc.AMEND_LOCKED.format(locked=locked)
    present = _ws_present(ctx)
    if present is None:
        return "There is no Preliminary Docs folder yet."
    if not present:
        return f"{step_statement.output_name(ctx)} is not in Preliminary Docs yet ({step_ref('statement')})."
    try:
        if markers.on_record(ctx.matter_id, "initial_ws"):
            return "The signed statement is on file: a change now is a person's job."
    except Exception:
        return "It could not be read whether the signed statement is on file."
    try:
        if cc.signed_ws(ctx):
            return "The signed statement is on file: a change now is a person's job."
    except Exception:
        pass
    return ""


def _utc(value: str) -> Any:
    import datetime as dt

    try:
        moment = dt.datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)


def signed_after_reply(ctx: Context, reply: dict[str, str]) -> bool:
    from onboarding.pipeline import markers

    try:
        stored = markers._stored(ctx.matter_id, "initial_ws", None)
    except Exception:
        return False
    signed, asked = _utc((stored or {}).get("date", "")), _utc(reply.get("recorded_utc", ""))
    return bool(signed and asked and signed > asked)


def email_hint(ctx: Context) -> str:
    try:
        from vergil import statement_replies

        reply = statement_replies.get_reply(ctx.matter_id)
    except Exception:
        return ""
    return str(reply.get("note") or "") if reply and reply.get("state") == "amend" else ""


def shown_round(row: dict[str, Any]) -> dict[str, Any]:
    review = row["review"]
    return {
        "round": row["round"],
        "status": row["status"],
        "prepared_by": row["prepared_by"],
        "prepared_utc": row["prepared_utc"],
        "paragraphs": review.get("paragraphs") or [],
        "questions": review.get("questions") or [],
        "ai_questions": review.get("ai_questions") or [],
        "unplaced": review.get("unplaced") or [],
        "db_updates": review.get("db_updates") or [],
        "repeats": review.get("repeats") or [],
        "notes": review.get("notes") or [],
    }


def _to_check(review: dict[str, Any]) -> int:
    return sum(1 for p in review.get("paragraphs") or [] if p.get("flags"))


def status(ctx: Context) -> dict[str, Any]:
    rows = rounds(ctx.matter_id)
    done = counted(rows)
    current = open_round(rows)
    blocked = "" if current else start_blocked(ctx)
    amend = {
        "rounds": len(done),
        "flagged": len(done) >= FLAG_FROM_ROUND,
        "can_start": not current and not blocked,
        "start_blocked": ("Round " + str(current["round"]) + " is waiting: approve or discard it first.") if current else blocked,
        "email_hint": "" if current else email_hint(ctx),
        "open": shown_round(current) if current else None,
    }
    detail = [f"Rounds so far: {len(done)}."] if done else []
    if current:
        review = current["review"]
        changed = len(review.get("paragraphs") or [])
        if current["status"] == SAVED:
            summary = f"Round {current['round']}: the amended statement is saved; the email is not drafted yet. Approve again to draft it."
        else:
            summary = (
                f"Round {current['round']} is ready for the owner: {changed} paragraph(s) changed, {_to_check(review)} to check, "
                f"{len(review.get('questions') or [])} question(s) from the client. Nothing is saved or sent until it is approved."
            )
        return result("attention", summary, detail, can_run=False, actor=ACTOR_YOU, amend=amend)
    summary = "Used only when the client asks for changes to the draft statement."
    reply = pending_reply(ctx, rows)
    if reply and blocked and signed_after_reply(ctx, reply):
        reply = None
    if reply:
        if blocked:
            return result("attention", f"The client asked for changes, but a round cannot start: {blocked}", [*detail, f"Their words: {str(reply.get('note') or '')[:200]}"], can_run=False, actor=ACTOR_YOU, amend=amend)
        return result("todo", "The client has asked for changes to the draft statement. Make them from their reply.", [*detail, f"Their words: {str(reply.get('note') or '')[:200]}"], can_run=True, run_label=AUTO_ROUND_VARIANT["label"], variants=[AUTO_ROUND_VARIANT], actor=ACTOR_FLOW, amend=amend)
    if done:
        last = done[-1]
        if last["status"] == SENT:
            detail.append(f"Round {last['round']} was sent to the client on {_sent_words(ctx.matter_id, last['round'])}.")
        else:
            summary = f"Round {last['round']} was {('approved and drafted' if last['status'] == DRAFTED else last['status'])}. " + summary
    if blocked:
        detail.append(blocked)
    skipped = skipped_why(ctx)
    if skipped:
        return result(NOT_NEEDED, f"Not needed: {skipped}", detail, can_run=False, actor="", amend=amend)
    if done:
        waiting = "Waiting for the client's reply to the amended statement: approve it, or ask for more changes."
    else:
        waiting = f"Waiting for the client: they sign the statement through the link sent with it (the signed copy is filed and this step reads not needed), or ask for changes (this step). A client who approves by reply leaves {step_ref('ws_sign')} to a person."
    return result("blocked", waiting, detail, can_run=False, actor=ACTOR_FLOW, amend=amend)


def _sent_words(matter_id: str, round_no: int, *, db_path: str | Path | None = None) -> str:
    import datetime as dt
    from zoneinfo import ZoneInfo

    from onboarding.pipeline import sent_watch

    try:
        with ops_db.connect(db_path) as conn:
            sent_watch.ensure_table(conn)
            row = conn.execute(
                "SELECT sent_utc FROM pipeline_sent_watch WHERE matter_id = ? AND step = ? AND round = ? AND status = 'sent' ORDER BY watch_id DESC LIMIT 1",
                (str(matter_id), STEP, int(round_no)),
            ).fetchone()
        moment = dt.datetime.fromisoformat(str(row[0]).replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/London"))
        return moment.strftime("%d %b %Y at %H:%M").lstrip("0")
    except Exception:
        return "an earlier date"


def on_sent(row: dict[str, Any], *, db_path: str | Path | None = None) -> None:
    from onboarding import pipeline as pl

    matter_id, round_no = str(row["matter_id"]), int(row["round"])
    with ops_db.connect(db_path) as conn:
        conn.execute("UPDATE pipeline_amend_rounds SET status = ? WHERE matter_id = ? AND round_no = ? AND status = ?", (SENT, matter_id, round_no, DRAFTED))
        conn.commit()
    try:
        pl.mark_done(matter_id, STEP, pl.FOUND_BY, f"Round {round_no} was sent to the client.", db_path=db_path, source=pl.SENT_SOURCE)
    except PipelineError:
        pass


def skipped_why(ctx: Context) -> str:
    from onboarding.pipeline import markers, step_court_email, ws_signing

    signed = ws_signing.signed_statement(ctx)
    if signed:
        return f"the client's signed statement is already on file ({signed}): signing it was their approval."
    if ws_signing.approved(ctx):
        if ws_signing.draft_envelope_out(ctx):
            return "the client approved the draft statement and has a signing link for it already."
        return f"the client approved the draft statement, so it goes straight to {step_ref('ws_sign')}."
    if ws_signing.blocker(ctx)[0] in (ws_signing.MADE, ws_signing.EXISTS):
        return "the signing version of the statement has already been made."
    try:
        if markers.on_record(ctx.matter_id, "initial_ws"):
            return "the signed statement is on file."
        if step_court_email.gone_to_court(ctx)[0]:
            return "the application has already gone to the court."
    except Exception:
        return ""
    return ""


AUTO_ROUND = "auto_round"
AUTO_VARIANT = AUTO_ROUND
AUTO_ROUND_VARIANT = {"key": AUTO_ROUND, "label": "Make the client's changes from their reply"}


def marked_since(matter_id: str, since: str) -> bool:
    from onboarding import pipeline as pl

    if not (pl.done_views(matter_id).get(STEP) or {}).get("outside"):
        return False
    marks = [str(e.get("created_utc") or "") for e in pl.events(matter_id, limit=1000) if e["step"] == STEP and e["status"] == pl.OUTSIDE_EVENT]
    return bool(marks) and max(marks) >= since


def pending_reply(ctx: Context, rows: list[dict[str, Any]] | None = None) -> dict[str, str] | None:
    try:
        from vergil import statement_replies

        reply = statement_replies.get_reply(ctx.matter_id)
    except Exception:
        return None
    if not reply or reply.get("state") != "amend" or not str(reply.get("note") or "").strip():
        return None
    since = str(reply.get("recorded_utc") or "")
    if marked_since(ctx.matter_id, since):
        return None
    if any(str(r["prepared_utc"] or "") >= since for r in (rounds(ctx.matter_id) if rows is None else rows)):
        return None
    return reply


def board_submission(ctx: Context, reply: dict[str, str]) -> dict[str, Any] | None:
    try:
        from amend_board import links, pull
        from vergil import statement_replies

        conn = links.open_store()
        try:
            row = conn.execute(
                "SELECT s.payload_json, s.submitted_at, l.draft_id FROM submissions s JOIN links l USING (token_hash) "
                "WHERE l.matter_id = ? ORDER BY s.submitted_at DESC LIMIT 1", (str(ctx.matter_id),),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        payload = json.loads(row[0])
        stored = " ".join(pull.compose_note(payload, row[1], row[2]).split())[: statement_replies.NOTE_MAX]
        return payload if stored == str(reply.get("note") or "") else None
    except Exception:
        return None


def auto_blocker(ctx: Context) -> str:
    from agents import auto_draft_hold

    held, why = auto_draft_hold.is_held()
    if held:
        return f"the auto-draft hold is on ({why})." if why else "the auto-draft hold is on."
    return "" if ctx.email else "the client has no email address on record, so the amended statement's email cannot be drafted."


AUTO_APPROVE_ENV = "AMEND_AUTO_APPROVE"
VERIFY_ROUND = "verify_round"
_VERIFIABLE_FLAGS = (
    "A new paragraph:",
    "Not in the new text:",
    "The client asked for a removal: confirm it.",
    "The paragraph is removed and the later ones renumbered",
)


def _unattended_ok(review: dict[str, Any]) -> tuple[bool, str]:
    if os.environ.get(AUTO_APPROVE_ENV, "1").strip() == "0":
        return False, "unattended approval is switched off."
    if review.get("questions"):
        return False, "the client put a question to us, which needs an answer from a person."
    if review.get("unplaced"):
        return False, "a change could not be placed."
    if review.get("repeats"):
        return False, "the client asked for something again."
    for paragraph in review.get("paragraphs") or []:
        for flag in paragraph.get("flags") or []:
            if flag.get("kind") != amend.FLAG_REVIEW or not str(flag.get("text") or "").startswith(_VERIFIABLE_FLAGS):
                return False, "a paragraph carries a flag a machine check cannot clear."
    return True, ""


def _verified_for_auto(current: dict[str, Any], email_text: str, db_path: str | Path | None = None) -> tuple[bool, str]:
    review = dict(current["review"])
    ok, why = _unattended_ok(review)
    if not ok:
        return False, why
    verdict = amend_verify.verify(review, email_text, amend.openrouter_call)
    review["verified"] = verdict
    _update(current["round_id"], review_json=json.dumps(review, ensure_ascii=False), db_path=db_path)
    return bool(verdict["ok"]), amend_verify.verdict_text(verdict)


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    if variant == VERIFY_ROUND:
        return _verify_open_round(ctx, by or "auto")
    if variant != AUTO_ROUND:
        return {"ok": False, "summary": f"{step_ref('amend').capitalize()} starts from its own form on the Case flow tab: paste the client's email there."}
    reply = pending_reply(ctx)
    if not reply:
        return {"ok": False, "summary": "No amend reply from the client is waiting."}
    who = by or "auto"
    board = board_submission(ctx, reply)
    try:
        prepare(ctx.matter_id, who, str(reply.get("note") or ""), ctx=ctx, board_payload=board)
    except PipelineError as exc:
        return {"ok": False, "summary": f"Nothing was prepared: {exc}"[:300]}
    current = open_round(rounds(ctx.matter_id))
    if not current:
        return {"ok": False, "summary": "The round was prepared but cannot be found."}
    review = current["review"]
    if review.get("design") == amend.DESIGN_BOARD:
        return _board_round(ctx, current, review, who)
    unclear = _to_check(review) + len(review.get("questions") or []) + len(review.get("unplaced") or [])
    ai_edited = review.get("design", "pipeline") != "pipeline"
    held_note = ""
    if ai_edited:
        cleared, held_note = _verified_for_auto(current, str(reply.get("note") or ""))
        if cleared:
            ai_edited, unclear = False, 0
    if unclear or ai_edited:
        return {
            "ok": True,
            "instance": f"round:{current['round']}",
            "summary": (f"Round {current['round']} is ready for the owner: {unclear} point(s) to check, so nothing is saved or drafted until it is approved." if unclear else f"Round {current['round']} is ready for the owner: the changes were written by a model, so nothing is saved or drafted until it is approved.") + (f" {held_note}" if held_note else ""),
        }
    out = approve(ctx.matter_id, who, current["round"], ctx=ctx)
    return {"ok": bool(out["ok"]), "summary": str(out["message"])[:300], "instance": f"round:{current['round']}", "links": out.get("links") or []}


def _board_round(ctx: Context, current: dict[str, Any], review: dict[str, Any], who: str) -> dict[str, Any]:
    if review.get("unplaced"):
        return {
            "ok": True, "instance": f"round:{current['round']}",
            "summary": f"Round {current['round']} is ready for the owner: {len(review['unplaced'])} change(s) could not be placed automatically, so nothing is saved or drafted until it is approved.",
        }
    if not review.get("paragraphs") and not review.get("renames"):
        return _unchanged_round(ctx, current, who)
    out = approve(ctx.matter_id, who, current["round"], ctx=ctx)
    return {"ok": bool(out["ok"]), "summary": str(out["message"])[:300], "instance": f"round:{current['round']}", "links": out.get("links") or []}


def _unchanged_round(ctx: Context, current: dict[str, Any], who: str) -> dict[str, Any]:
    from onboarding.pipeline import board_email

    discard(ctx.matter_id, who, current["round"], ctx=ctx)
    try:
        made = board_email.make(ctx, step=STEP, watch_round=current["round"], arm_when_fits=True, reuse_page=True)
    except Exception as exc:
        return {"ok": False, "summary": f"Round {current['round']}: the client changed no paragraph, but the page could not be sent again ({type(exc).__name__}). Send it by hand.", "instance": f"round:{current['round']}"}
    return {"ok": True, "instance": f"round:{current['round']}", "summary": f"Round {current['round']}: the client changed no paragraph, so the statement stands and " + ("their page shows it again, on the same address." if made.get("published") else "the page was sent to them again with a new link.")}


def _proofread_saved(data: bytes, ctx: Context, earlier: bytes | None = None) -> tuple[bytes, dict[str, Any]]:
    try:
        if earlier is not None:
            try:
                if step_statement.unchecked_mark(ctx):
                    earlier = None
            except Exception:
                earlier = None
        fixed, report = amend_proofread.proofread_docx(data, [ctx.client_name, ctx.respondent], only_changed_from=earlier)
    except Exception as exc:
        return data, {"checked": False, "failures": -1, "corrections": [], "kept": [], "error": type(exc).__name__}
    return fixed, report


def _verify_open_round(ctx: Context, who: str) -> dict[str, Any]:
    current = open_round(rounds(ctx.matter_id))
    if not current or current["status"] != PREPARED:
        return {"ok": False, "summary": "No prepared round is waiting to be checked."}
    review = current["review"]
    if review.get("design", "pipeline") == "pipeline":
        return {"ok": False, "summary": "This round was made by the small-job pipeline and is approved by the normal route."}
    cleared, note = _verified_for_auto(current, str(current.get("email_text") or ""))
    if not cleared:
        return {"ok": True, "instance": f"round:{current['round']}", "summary": f"Round {current['round']} stays for the owner. {note}"[:300]}
    out = approve(ctx.matter_id, who, current["round"], ctx=ctx)
    return {"ok": bool(out["ok"]), "summary": str(out["message"])[:300], "instance": f"round:{current['round']}", "links": out.get("links") or []}




def _ws_path(ctx: Context) -> str:
    return f"{step_statement.prelim_path(ctx)}/{step_statement.output_name(ctx)}"


def _record_saved(matter_id: str, round_no: int, item: Any, path: str, data: bytes, who: str, db_path: str | Path | None) -> None:
    try:
        from onboarding.pipeline import provenance

        provenance.record_saved_file(
            matter_id, source=provenance.SOURCE_AMEND, kind="amended_ws", round_no=int(round_no or 0),
            item=item if isinstance(item, dict) else None, path=path, data=data, saved_by=f"Case flow amend, approved by {who}", db_path=db_path,
        )
    except Exception:
        pass


def _download_ws(ctx: Context) -> bytes:
    return step_statement._download({"_dir": step_statement.prelim_path(ctx), "name": step_statement.output_name(ctx)})


def _picture(ctx: Context, db_path: str | Path | None) -> dict[str, Any]:
    from onboarding import pipeline as pl

    forget_done(ctx.matter_id, STEP, db_path=db_path)
    forget_cached(ctx.matter_id)
    return pl.pipeline(ctx.matter_id, ctx=pl._fresh(ctx), db_path=db_path)


def _flag(ctx: Context, round_no: int, who: str) -> str:
    if round_no < FLAG_FROM_ROUND:
        return ""
    try:
        from vergil import client_edits

        client_edits.set_flag(matter_id=ctx.matter_id, flag_name="flagged", is_set=True, set_by=who, reason=FLAG_REASON)
        return " The client is flagged (3 or more rounds)."
    except Exception as exc:
        return f" The client could not be flagged ({type(exc).__name__}): flag them by hand."


def prepare(
    matter_id: str, by: str, email_text: str, *, call=None, ctx: Context | None = None, db_path: str | Path | None = None,
    board_payload: dict[str, Any] | None = None, renames: dict[str, str] | None = None,
) -> dict[str, Any]:
    from onboarding import pipeline as pl
    from onboarding.pipeline import amend

    ctx, who = pl._open_matter(matter_id, by, ctx=ctx, db_path=db_path)
    text = str(email_text or "").strip()
    if not text:
        raise PipelineError("paste the client's email first")
    if len(text) > EMAIL_MAX:
        raise PipelineError(f"the email is too long (over {EMAIL_MAX} characters): paste the part about the statement")
    with step_claim(ctx.matter_id, f"{STEP}:prepare", who, db_path=db_path):
        rows = rounds(ctx.matter_id, db_path=db_path)
        current = open_round(rows)
        if current:
            raise PipelineError(f"round {current['round']} is waiting for the owner: approve or discard it first")
        blocked = start_blocked(ctx)
        if blocked:
            raise PipelineError(blocked)
        ws = _download_ws(ctx)
        paragraphs = amend.statement_paragraphs(ws)
        if not paragraphs:
            raise PipelineError(f"{step_statement.output_name(ctx)} has no numbered paragraphs to amend")
        round_no = len(counted(rows)) + 1
        if board_payload is not None:
            review = amend.review_from_board(paragraphs, board_payload, round_no=round_no, opening=amend.opening_line(ws), known_names=[ctx.client_name, ctx.respondent], lettered=amend.lettered_points(ws))
            if renames:
                review["renames"] = {**review.get("renames", {}), **renames}
            review["ai_questions"] = []
            attached_note = ""
        else:
            extra, attached_note = amend_attachment.attached_changes(text, ctx.email, ws)
            if extra:
                text = f"{text}\n\n{extra}"
            try:
                review = amend.prepare_review(paragraphs, text, call or amend.openrouter_call, earlier=earlier_rounds(rows), round_no=round_no)
            except amend.AmendError as exc:
                log_event(ctx.matter_id, STEP, "failed", f"Round {round_no} not prepared: {exc}."[:300], who, get_mode(db_path=db_path), db_path=db_path, instance=f"round:{round_no}")
                raise PipelineError(f"nothing was prepared: {exc}") from exc
            review["ai_questions"] = _draft_questions(review, text, rows, call or amend.openrouter_call) if round_no >= QUESTIONS_FROM_ROUND else []
        now = ops_db.utc_now_z()
        try:
            with ops_db.connect(db_path) as conn:
                conn.execute(
                    "INSERT INTO pipeline_amend_rounds (matter_id, round_no, status, email_text, review_json, prepared_by, prepared_utc) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (ctx.matter_id, round_no, PREPARED, text, json.dumps(review), who, now),
                )
                conn.commit()
        except sqlite3.IntegrityError as exc:
            raise PipelineError("another round was prepared for this statement while this one was being made: look at it first") from exc
        flagged = _flag(ctx, round_no, who)
        summary = (
            f"Round {round_no} prepared for the owner: {len(review['paragraphs'])} paragraph(s) changed, {_to_check(review)} to check, "
            f"{len(review['questions'])} question(s), {len(review['unplaced'])} to place by hand. Nothing saved or sent.{flagged}"
            + (f" {attached_note}" if attached_note else "")
        )
        log_event(ctx.matter_id, STEP, "ok", summary[:300], who, get_mode(db_path=db_path), db_path=db_path, instance=f"round:{round_no}")
    return _picture(ctx, db_path)


MANUAL_EDIT_MAX = 4_000


def manual_statement(matter_id: str, by: str, *, ctx: Context | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    from onboarding import pipeline as pl
    from onboarding.pipeline import amend

    ctx, _who = pl._open_matter(matter_id, by, ctx=ctx, db_path=db_path)
    rows = rounds(ctx.matter_id, db_path=db_path)
    current = open_round(rows)
    if current:
        raise PipelineError(f"round {current['round']} is waiting for the owner: approve or discard it first")
    blocked = start_blocked(ctx)
    if blocked:
        raise PipelineError(blocked)
    ws = _download_ws(ctx)
    paragraphs = [{"para": p["para"], "text": p["text"]} for p in amend.statement_paragraphs(ws)]
    if not paragraphs:
        raise PipelineError(f"{step_statement.output_name(ctx)} has no numbered paragraphs to amend")
    opening = amend.opening_line(ws)
    if opening:
        paragraphs.insert(0, {"para": 0, "text": opening})
    return {"round": len(counted(rows)) + 1, "paragraphs": paragraphs}


def prepare_manual(
    matter_id: str, by: str, changes: list[dict[str, Any]], *, ctx: Context | None = None, db_path: str | Path | None = None,
    renames: dict[str, str] | None = None,
) -> dict[str, Any]:
    from onboarding import pipeline as pl

    renames = {str(o).strip(): str(n).strip() for o, n in (renames or {}).items() if str(o).strip() and str(n).strip()}
    if not isinstance(changes, list) or (not changes and not renames):
        raise PipelineError("change at least one paragraph first")
    page = manual_statement(matter_id, by, ctx=ctx, db_path=db_path)
    text_of = {p["para"]: p["text"] for p in page["paragraphs"]}
    clean: dict[int, dict[str, Any]] = {}
    for change in changes:
        if not isinstance(change, dict):
            raise PipelineError("each change must be a paragraph with its text")
        para, before, after = change.get("para"), change.get("before"), change.get("after")
        if isinstance(para, bool) or not isinstance(para, int) or para not in text_of:
            raise PipelineError(f"paragraph {para} is not in the statement")
        if not isinstance(after, str) or not isinstance(before, str):
            raise PipelineError(f"the text for paragraph {para} must be text")
        words = " ".join(after.split())
        if not words:
            raise PipelineError(f"paragraph {para} is empty: a paragraph cannot be removed here")
        if len(words) > MANUAL_EDIT_MAX:
            raise PipelineError(f"paragraph {para} is too long (over {MANUAL_EDIT_MAX} characters)")
        if " ".join(before.split()) != " ".join(text_of[para].split()):
            raise PipelineError(f"paragraph {para} has changed since you opened this page: open it again")
        if words != " ".join(text_of[para].split()):
            clean[para] = {"para": para, "before": text_of[para], "after": words}
    if not clean and not renames:
        raise PipelineError("nothing was changed: edit a paragraph first")
    who = pl._open_matter(matter_id, by, ctx=ctx, db_path=db_path)[1]
    note = f"Edited by {who} on the staff Manually edit page ({len(clean)} paragraph(s)" + (f", names {', '.join(f'{o} to {n}' for o, n in renames.items())} everywhere" if renames else "") + ")."
    return prepare(matter_id, by, note, ctx=ctx, db_path=db_path, board_payload={"paragraphs": [clean[k] for k in sorted(clean)], "details": []}, renames=renames)


def _earlier_questions(rows: list[dict[str, Any]], skip_round_id: int | None = None) -> list[str]:
    return [
        str(q.get("question") or "")
        for r in rows
        if r["round_id"] != skip_round_id and r["status"] != DISCARDED
        for q in (r["review"].get("ai_questions") or [])
        if isinstance(q, dict)
    ]


def _draft_questions(review: dict[str, Any], email_text: str, rows: list[dict[str, Any]], call, skip_round_id: int | None = None) -> list[dict[str, str]]:
    from onboarding.pipeline import amend_questions

    try:
        return amend_questions.generate(review, email_text, _earlier_questions(rows, skip_round_id), call)
    except Exception:
        return []


def add_questions(
    matter_id: str, round_id: int | None = None, *, call=None, db_path: str | Path | None = None
) -> dict[str, Any]:
    from onboarding.pipeline import amend

    rows = rounds(str(matter_id), db_path=db_path)
    if round_id is None:
        current = open_round(rows)
    else:
        current = next((r for r in rows if r["round_id"] == int(round_id) and r["status"] in OPEN), None)
    if not current:
        raise PipelineError("there is no open round to add questions to")
    questions = _draft_questions(current["review"], current["email_text"] or "", rows, call or amend.openrouter_call, skip_round_id=current["round_id"])
    with ops_db.connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT review_json FROM pipeline_amend_rounds WHERE round_id = ?", (current["round_id"],)).fetchone()
        try:
            review = json.loads(row[0] or "{}")
        except ValueError:
            review = {}
        review = review if isinstance(review, dict) else {}
        review["ai_questions"] = questions
        conn.execute("UPDATE pipeline_amend_rounds SET review_json = ? WHERE round_id = ?", (json.dumps(review), current["round_id"]))
        conn.commit()
    return {"round": current["round"], "round_id": current["round_id"], "questions": questions}


def discard(matter_id: str, by: str, round_no: int, *, ctx: Context | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    from onboarding import pipeline as pl

    ctx, who = pl._open_matter(matter_id, by, ctx=ctx, db_path=db_path)
    current = open_round(rounds(ctx.matter_id, db_path=db_path))
    if not current or current["round"] != int(round_no):
        raise PipelineError(f"round {round_no} is not waiting for the owner")
    if current["status"] != PREPARED:
        raise PipelineError(f"round {round_no}'s statement is already saved: approve it again to draft the email")
    _update(current["round_id"], status=DISCARDED, decided_by=who, decided_utc=ops_db.utc_now_z(), db_path=db_path)
    log_event(ctx.matter_id, STEP, "info", f"Round {round_no} discarded by {who}. Nothing was saved or sent.", who, get_mode(db_path=db_path), db_path=db_path, instance=f"round:{round_no}")
    return _picture(ctx, db_path)


def check_edits(review: dict[str, Any], edits: dict[str, Any] | None) -> dict[str, str]:
    from onboarding.pipeline import amend

    if not edits:
        return {}
    if not isinstance(edits, dict):
        raise PipelineError("edits must be a map of paragraph id to text")
    if len(edits) > EDIT_MAX_COUNT:
        raise PipelineError("there are too many edited paragraphs")
    by_id = {str(p.get("id")): p for p in review.get("paragraphs") or []}
    out: dict[str, str] = {}
    for key, value in edits.items():
        pid = str(key)
        para = by_id.get(pid)
        if para is None:
            raise PipelineError(f"{pid} is not a paragraph of this round")
        if para.get("delete"):
            raise PipelineError(f"{pid} is a deletion: it cannot be edited (tick Keep the original to stop it)")
        if not isinstance(value, str):
            raise PipelineError(f"the text for {pid} must be text")
        text = re.sub(r"\s*[\r\n]+\s*", " ", value).strip()
        if not text:
            raise PipelineError(f"the edited text for {pid} is empty: tick Keep the original, or discard the round")
        if len(text) > EDIT_MAX:
            raise PipelineError(f"the edited text for {pid} is too long (over {EDIT_MAX} characters)")
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
            raise PipelineError(f"the edited text for {pid} has characters a statement cannot hold")
        if amend._NUMBER_RE.match(text):
            raise PipelineError(f"the edited text for {pid} starts with a paragraph number: leave the numbering to the statement")
        out[pid] = text
    return out


def amended_docx(
    original: bytes, review: dict[str, Any], keep_original: set[str], edits: dict[str, str] | None = None
) -> tuple[bytes, list[int], list[dict[str, Any]]]:
    from onboarding.pipeline import amend

    edits = edits or {}
    chosen = []
    for p in review.get("paragraphs") or []:
        if p.get("id") in keep_original:
            continue
        if p.get("id") in edits:
            p = {**p, "model_after": p.get("after"), "after": edits[p["id"]], "edited": True}
        chosen.append(p)
    renames = review.get("renames") or {}
    if not chosen and not renames:
        raise PipelineError("every change is kept as the original: discard the round instead")
    now = {p["para"]: p["text"] for p in amend.statement_paragraphs(original)}
    before = review.get("before") or {}
    if {str(k) for k in now} != set(before) or any(amend.normalise(now[int(k)]) != amend.normalise(v) for k, v in before.items()):
        raise PipelineError("the statement has changed since this round was prepared: discard it and prepare it again")
    subs = [p for p in chosen if p.get("sub")]
    chosen_main = [p for p in chosen if not p.get("sub")]
    if subs:
        now_sub = {f"{r['para']}({r['sub']})": r["text"] for r in amend.lettered_points(original)}
        was_sub = review.get("before_sub") or {}
        for p in subs:
            label = p.get("label") or f"{p['para']}({p['sub']})"
            if label not in now_sub or label not in was_sub or amend.normalise(now_sub[label]) != amend.normalise(was_sub[label]):
                raise PipelineError("the statement has changed since this round was prepared: discard it and prepare it again")
    sub_changes = {(int(p["para"]), str(p["sub"])): p["after"] for p in subs}
    changes = {int(p["para"]): p["after"] for p in chosen_main if p.get("para") is not None and not p.get("delete")}
    deletions = [int(p["para"]) for p in chosen_main if p.get("para") is not None and p.get("delete")]
    additions = [p["after"] for p in chosen_main if p.get("para") is None]
    try:
        data = amend.apply_to_docx(original, changes, additions, deletions, sub_changes=sub_changes) if chosen else original
        if renames:
            data, _made = amend.rename_everywhere(data, renames)
    except amend.AmendError as exc:
        raise PipelineError(f"the statement was not changed: {exc}") from exc
    return data, sorted({*changes, *deletions, *(k[0] for k in sub_changes)}), chosen


def _questions_block(client_questions: list[str]) -> str:
    lines = [html.escape(q) for q in client_questions]
    items = "<br>".join(f"{n}. {q}" for n, q in enumerate(lines, 1))
    return (
        "While reading your statement we noticed a few points that we would be grateful if you could clarify:<br>"
        f"{items}<br>You are welcome to reply with your answers, or reply &ldquo;AMEND&rdquo; if you would like any changes made."
    )


def email(
    ctx: Context, *, answers: str, questions: int, loa: str, loa_url: str, client_questions: list[str] | None = None, ws_signing_url: str = "",
    asked_of_us: list[str] | None = None, changes: str = "",
    statement_paragraphs: list[str] | None = None,
) -> tuple[str, str]:
    from onboarding.pipeline import court_common as cc
    from onboarding.pipeline import step_email, ws_signing

    subject, body = cc.load_template(SIGNING_TEMPLATE if ws_signing_url else TEMPLATE)
    area = ws_signing.signing_area(ws_signing_url, loa, loa_url, statement_paragraphs) if ws_signing_url else None
    if area is None and loa != ws_signing.LOA_PENDING:
        body = cc.drop_lines(body, ["LOA_LINK_PARAGRAPH"])
    if area is not None and not area["loa_note"]:
        body = cc.drop_lines(body, ["LOA_NOTE"])
    if not changes:
        body = cc.drop_lines(body, ["CHANGES_BOX"])
    answer_text = str(answers or "").strip()
    asked = [q for q in (client_questions or []) if str(q).strip()]
    if not answer_text and not questions and not asked:
        body = cc.drop_lines(body, ["ANSWERS_PARAGRAPH"])
    values = {"CLIENT_SALUTATION": html.escape(step_email._first_name(ctx.client_name))}
    if changes:
        values["CHANGES_BOX"] = changes
    if answer_text:
        values["ANSWERS_PARAGRAPH"] = "<br>".join(html.escape(line) for line in answer_text.splitlines())
    elif questions:
        listed = [str(q).strip() for q in (asked_of_us or []) if str(q).strip()]
        values["ANSWERS_PARAGRAPH"] = _asked_block(listed) if listed else ANSWERS_PLACEHOLDER
    if asked:
        block = _questions_block(asked)
        values["ANSWERS_PARAGRAPH"] = f"{values['ANSWERS_PARAGRAPH']}<br><br>{block}" if values.get("ANSWERS_PARAGRAPH") else block
    if area is not None:
        values.update({"WS_SIGNING_LINK": area["block"], "SIGN_INTRO": area["intro"], "LOA_NOTE": area["loa_note"]})
    elif loa == ws_signing.LOA_PENDING:
        values["LOA_LINK_PARAGRAPH"] = email_button.button(loa_url, ws_signing.LOA_BUTTON_LABEL)
    return subject, cc.fill(body, values, escape=False)


def approve(
    matter_id: str,
    by: str,
    round_no: int,
    *,
    answers: str = "",
    keep_original: list[str] | None = None,
    client_questions: list[str] | None = None,
    edits: dict[str, str] | None = None,
    ctx: Context | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    import graph_files

    from onboarding import pipeline as pl
    from onboarding.pipeline import court_common as cc
    from onboarding.pipeline import step_email, ws_signing

    ctx, who = pl._open_matter(matter_id, by, ctx=ctx, db_path=db_path)
    if len(str(answers or "")) > ANSWERS_MAX:
        raise PipelineError(f"the answers are too long (over {ANSWERS_MAX} characters)")
    current = open_round(rounds(ctx.matter_id, db_path=db_path))
    if not current or current["round"] != int(round_no):
        raise PipelineError(f"round {round_no} is not waiting for the owner")
    locked = cc.locked_folder(ctx) if current["status"] == PREPARED else ""
    if locked:
        raise PipelineError(cc.AMEND_LOCKED.format(locked=locked))
    review = dict(current["review"])
    if client_questions is not None:
        from onboarding.pipeline import amend_questions

        final = amend_questions.clean_final(client_questions)
        review["ai_questions"] = [{"id": f"q{n}", "question": q, "quote": ""} for n, q in enumerate(final, 1)]
        _update(current["round_id"], review_json=json.dumps(review), db_path=db_path)
    mode = get_mode(db_path=db_path)
    instance = f"round:{current['round']}"
    token = graph_files.token()
    prelim = step_statement.prelim_path(ctx)
    if current["status"] == PREPARED:
        keep = {str(k) for k in (keep_original or [])}
        owner_text = check_edits(review, edits)
        original = _download_ws(ctx)
        data, applied, chosen = amended_docx(original, review, keep, owner_text)
        data, review["respelt"] = amend_proofread.respell_names(data, review.get("db_updates") or [])
        data, review["spelling"] = _proofread_saved(data, ctx, earlier=original)
        backup = backup_name(ctx, current["round"])
        cc.upload_new(original, f"{prelim}/{backup}", token)
        with tempfile.TemporaryDirectory(prefix="caseflow-amend-") as tmp:
            local = Path(tmp) / step_statement.output_name(ctx)
            local.write_bytes(data)
            from onboarding.pipeline.folder_guard import before_write

            target = before_write(_ws_path(ctx))
            saved_item = graph_files.upload(local, target, token, conflict_behavior="replace")
        _record_saved(ctx.matter_id, current["round"], saved_item, target, data, who, db_path)
        review.update(applied=applied, kept_original=sorted(keep), approved_by=who)
        hand = {p["id"]: p for p in chosen if p.get("edited")}
        if hand:
            review["edited"] = sorted(hand)
            review["paragraphs"] = [hand.get(p.get("id"), p) for p in review.get("paragraphs") or []]
            review["notes"] = [*(review.get("notes") or []), "Hand-edited by the owner: " + ", ".join(
                (f"paragraph {p.get('label') or p['para']}" if p.get("para") is not None else "the new paragraph") for p in hand.values()
            ) + ". Check any proposed database update from them against the text used."]
        _update(current["round_id"], status=SAVED, review_json=json.dumps(review), decided_by=who, decided_utc=ops_db.utc_now_z(), db_path=db_path)
        saved_words = f"the amended statement is saved (the previous one kept as {backup})"
    else:
        saved_words = "the amended statement was already saved"
        try:
            saved = _download_ws(ctx)
            fixed, proof = _proofread_saved(saved, ctx)
            if proof.get("corrections"):
                with tempfile.TemporaryDirectory(prefix="caseflow-amend-") as tmp:
                    local = Path(tmp) / step_statement.output_name(ctx)
                    local.write_bytes(fixed)
                    from onboarding.pipeline.folder_guard import before_write

                    target = before_write(_ws_path(ctx))
                    saved_item = graph_files.upload(local, target, token, conflict_behavior="replace")
                _record_saved(ctx.matter_id, current["round"], saved_item, target, fixed, who, db_path)
                review["spelling"] = {**proof, "reread": True}
                _update(current["round_id"], review_json=json.dumps(review, ensure_ascii=False), db_path=db_path)
                saved_words += f"; read again, {len(proof['corrections'])} more correction(s)"
        except Exception:
            pass
    if not ctx.email:
        message = f"Round {current['round']} approved by {who}: {saved_words}. No email was drafted: the client has no email address on record. Add it, then approve again."
        log_event(ctx.matter_id, STEP, "failed", message[:300], who, mode, db_path=db_path, instance=instance)
        return {"ok": False, "message": message, "links": [], "pipeline": _picture(ctx, db_path)}
    try:
        ws_docx = _download_ws(ctx)
        loa, loa_url = ws_signing.loa_state(ctx)
        ws_url, signing_words, published_only = "", "", False
        if ws_signing.sends_drafts_for_signing(ctx):
            attach_docx, ws_pdf = ws_signing.signing_copies(ctx, token, ws_docx)
            ws_envelope, voided = ws_signing.send_draft_for_signing(ctx, ws_docx, token=token, pdf=ws_pdf)
            ws_url = ws_envelope.signing_url
            signing_words = f" {ws_signing.DRAFT_ENVELOPE_WORDS}{ws_envelope.envelope_id or ws_envelope.document_id} for it to sign online{ws_signing.voided_words(voided)}."
        else:
            attach_docx, ws_pdf = ws_docx, cc.pdf_of(_ws_path(ctx), token)
        board_page = review.get("design") == amend.DESIGN_BOARD and bool(ws_url)
        if board_page:
            from onboarding.pipeline import board_email

            checked = bool((review.get("spelling") or {}).get("checked", True))
            made = board_email.make(
                ctx, step=STEP, watch_round=int(current["round"]), arm_when_fits=checked, round_no=int(current["round"]) + 1, amended=True,
            )
            published_only = bool(made.get("published"))
            signing_words += (" Their page now shows it, on the same address: no email was drafted, they come back to the page." if published_only
                              else " The email links to their page with a new link.")
        else:
            asked = [str(q.get("question") or "") for q in review.get("ai_questions") or [] if isinstance(q, dict)]
            subject, body = email(
                ctx, answers=answers, questions=len(review.get("questions") or []), loa=loa, loa_url=loa_url, client_questions=asked, ws_signing_url=ws_url,
                asked_of_us=[str(q.get("client_words") or "") for q in review.get("questions") or [] if isinstance(q, dict)],
                changes=amend_email_changes.changes_html(review.get("paragraphs") or [], kept_original=review.get("kept_original") or []),
                statement_paragraphs=ws_signing.statement_lines(ws_docx),
            )
            stem = step_statement.output_name(ctx).rsplit(".", 1)[0]
            cc.make_draft(ctx, subject=subject, html_body=body, to=[ctx.email], files=[(f"{stem}.docx", attach_docx), (f"{stem}.pdf", ws_pdf)], source=SOURCE, auto_send=sent_watch.statement_to_client_ok(subject, [ctx.email], [f"{stem}.docx", f"{stem}.pdf"], body, ws_url) and bool((review.get("spelling") or {}).get("checked", True)), watch_step=STEP, watch_round=int(current["round"]), mail_class=MAIL_CLASS)
    except Exception as exc:
        message = f"Round {current['round']} approved by {who}: {saved_words}, but the email was not drafted ({pl._plain(exc)}). Approve again to draft it."
        log_event(ctx.matter_id, STEP, "failed", message[:300], who, mode, db_path=db_path, instance=instance)
        return {"ok": False, "message": message, "links": [], "pipeline": _picture(ctx, db_path)}
    _update(current["round_id"], status=DRAFTED, decided_by=who, decided_utc=ops_db.utc_now_z(), db_path=db_path)
    reminder = {ws_signing.LOA_PENDING: " Letter of Authority reminder included, with its existing link.", ws_signing.LOA_COMPLETED: ""}.get(
        loa, " The Letter of Authority's state could not be read, so the email says nothing about it: check it."
    )
    warning = step_email.address_warning(ctx)
    note = f" Check the address before sending: {warning}" if warning else ""
    placeholder = " Add your answers where the draft marks them." if review.get("questions") and not str(answers or "").strip() else ""
    drafted = "the email is drafted with it in Word and PDF, marked AI DRAFTED." if not published_only else "it is saved."
    message = f"Round {current['round']} approved by {who}: {saved_words}; {drafted}{signing_words}{reminder if not published_only else ''}{placeholder}{note}"
    links = list(ctx._cache.get(pl.RUN_LINKS) or [])
    log_event(ctx.matter_id, STEP, "ok", message[:600], who, mode, db_path=db_path, instance=instance, links=links)
    return {"ok": True, "message": message, "links": links, "pipeline": _picture(ctx, db_path)}

