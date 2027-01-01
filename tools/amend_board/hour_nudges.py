from __future__ import annotations

import datetime as dt
import hashlib
import html
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from amend_board import links, unsigned_flag

store = links.store

WAIT = dt.timedelta(hours=1)
WINDOW = dt.timedelta(days=10)
SLOTS = ("loa", "sign", "amend")
EDIT_EVENTS = ("amend", "edit_para", "edit_chip", "edit_detail", "undo")
STEP = "nudge"
SOURCE = "board-nudge"
BY = "Case flow"
MAIL_CLASS = "unsigned-signature-reminder"
TEMPLATE = "board-nudge-to-client.eml"
CLAIM_PREFIX = "board:"
PHONE = "01632 960000"

SUBJECT_DOCUMENTS = "Please sign the documents I sent you"
SUBJECT_STATEMENT = "Please sign your witness statement"
SUBJECT_STATEMENT_AGAIN = "A reminder to sign your witness statement"
REMINDER_SUBJECTS = (SUBJECT_DOCUMENTS, SUBJECT_STATEMENT, SUBJECT_STATEMENT_AGAIN, "A reminder to sign the documents I sent you",
                     "Please sign the document I sent you")


class Refused(Exception):
    pass


@dataclass(frozen=True)
class Link:
    token_hash: str
    matter_id: str
    state: str
    created_at: str
    events: dict[str, str] = field(default_factory=dict)
    last_edit: str = ""
    page_hash: str = ""

    def emailed_hashes(self) -> tuple[str, ...]:
        return tuple(h for h in (self.page_hash, self.token_hash) if h)


def _when(text: str) -> dt.datetime | None:
    return store.parse_z(text) if text else None


def _past(text: str, now: dt.datetime) -> bool:
    moment = _when(text)
    return moment is not None and moment + WAIT <= now


def due_slots(now: dt.datetime, link: Link, signing: Any, sent: set[str]) -> list[str]:
    from onboarding.pipeline import signing_state as ss

    if signing.case == ss.UNKNOWN or signing.case == ss.BOTH or link.state not in (store.LIVE, store.SIGNED):
        return []
    ws, loa, ev = signing.ws, signing.loa, link.events
    out: list[str] = []
    if "loa" not in sent and loa.state != ss.SIGNED and (_past(ev.get("loa", ""), now) or (ws.state == ss.SIGNED and _past(ws.since, now))):
        out.append("loa")
    if ws.state != ss.SIGNED:
        if "sign" not in sent and _past(ev.get("sign_open", ""), now):
            out.append("sign")
        if "amend" not in sent and link.state == store.LIVE:
            started = "amend" in ev and "finish" not in ev and _past(link.last_edit or ev["amend"], now)
            if started or (loa.state == ss.SIGNED and _past(loa.since, now)):
                out.append("amend")
    return out




def wording(slot: str, signing: Any, *, loa_first: bool = False, ws_first: bool = False, loa_link: str = "", ws_link: str = "", page_link: str = "") -> dict[str, Any]:
    from onboarding.pipeline import signing_state as ss

    if slot == "loa":
        lead = "Thank you for signing your witness statement. " if ws_first else "You opened your letter of authority but we have not yet received your signature. "
        return {
            "subject": SUBJECT_DOCUMENTS,
            "paragraphs": [lead + "We still need your letter of authority signed before we can act for you and take the next step. It only takes a moment: press the button below."],
            "buttons": [("Sign your letter of authority", loa_link)],
        }
    if slot == "sign":
        buttons = [("Sign your witness statement", ws_link)]
        text = "You opened your witness statement to sign it, but we have not yet received your signature. If it is correct, please press the button below to sign it."
        if signing.loa.state != ss.SIGNED and loa_link:
            text += " We also still need your letter of authority signed."
            buttons.append(("Sign your letter of authority", loa_link))
        return {"subject": SUBJECT_STATEMENT, "paragraphs": [text], "buttons": buttons}
    if loa_first:
        text = "Thank you for signing your letter of authority. Your witness statement is still waiting for you: please check it and sign it, or change anything that is wrong and send the changes to us. Your page is the button below."
    else:
        text = "You started changing your witness statement but we have not received your changes. Please open your page and press Finish and submit to send them to us, or sign the statement as it is."
    return {"subject": SUBJECT_STATEMENT_AGAIN, "paragraphs": [text], "buttons": [("Open your page", page_link)]}


def render(first_name: str, wording_: dict[str, Any]) -> str:
    from amend_board import build
    from onboarding.pipeline import court_common as cc, email_button, step_email

    _subject, body = cc.load_template(TEMPLATE)
    paragraphs = "".join(f"<div>{html.escape(p)}</div><div><br></div>" for p in wording_["paragraphs"])
    buttons = "".join(f"<div>{email_button.button(url, label)}</div><div><br></div>" for label, url in wording_["buttons"] if url)
    return cc.fill(
        body,
        {
            "FIRST_NAME": first_name,
            "NUDGE_BODY": paragraphs,
            "NUDGE_BUTTONS": buttons,
            "PHONE": PHONE,
            "FAQ_BUTTON": email_button.outline_button(build.FAQ_URL, step_email.FAQ_BUTTON_LABEL),
            "PROGRESS": email_button.progress(1, build.progress_url(1)),
        },
        escape=False,
    )


def page_link(mail: Any, client_email: str, token_hash: str | tuple[str, ...]) -> str:
    wanted = {token_hash} if isinstance(token_hash, str) else set(token_hash)
    newest = {"$top": "100", "$orderby": "sentDateTime desc", "$select": "toRecipients,body"}
    found = _link_in(_sent(mail, newest), client_email, wanted)
    if found or not _ADDRESS_RE.fullmatch(client_email.strip()):
        return found
    return _link_in(_sent(mail, {"$top": "100", "$search": f'"to:{client_email.strip()}"', "$select": "toRecipients,body"}), client_email, wanted)


_ADDRESS_RE = re.compile(r"[A-Za-z0-9._%+'\-]+@[A-Za-z0-9.\-]+")


def _sent(mail: Any, params: dict[str, str]) -> list[dict[str, Any]]:
    return mail.graph("GET", mail.mailbox_path("/mailFolders/sentitems/messages"), params=params).get("value", [])


def _link_in(rows: list[dict[str, Any]], client_email: str, wanted: set[str]) -> str:
    for row in rows:
        to = [str(r.get("emailAddress", {}).get("address") or "").lower() for r in row.get("toRecipients", [])]
        if client_email.strip().lower() not in to:
            continue
        for token in re.findall(re.escape(store_base()) + r"([A-Za-z0-9_\-]{16,})", str((row.get("body") or {}).get("content") or "")):
            if store.hash_token(token) in wanted:
                return store_base() + token
    return ""


def store_base() -> str:
    from amend_board import build

    return build.PAGE_BASE




def _key(link: Link) -> str:
    return CLAIM_PREFIX + link.token_hash[:24]


def claimed(conn: Any, link: Link) -> set[str]:
    return {r[0] for r in conn.execute("SELECT stage FROM pipeline_unsigned_reminders WHERE envelope_id = ?", (_key(link),))}


def claim(conn: Any, link: Link, slot: str, now: dt.datetime) -> bool:
    cur = conn.execute(
        "INSERT OR IGNORE INTO pipeline_unsigned_reminders (envelope_id, stage, matter_id, doc, made_utc) VALUES (?, ?, ?, ?, ?)",
        (_key(link), slot, link.matter_id, "board", store.utc_z(now)),
    )
    conn.commit()
    return cur.rowcount == 1


def settle(conn: Any, link: Link, slot: str, *, draft_id: str = "", note: str = "", release: bool = False) -> None:
    if release:
        conn.execute("DELETE FROM pipeline_unsigned_reminders WHERE envelope_id = ? AND stage = ?", (_key(link), slot))
    else:
        conn.execute("UPDATE pipeline_unsigned_reminders SET draft_id = ?, note = ? WHERE envelope_id = ? AND stage = ?", (draft_id, note[:300], _key(link), slot))
    conn.commit()


def make(link: Link, slot: str, signing: Any, *, mail: Any = None, db_path: Any = None) -> str:
    from agents.onboarding_loa import graph_mail_client_from_env
    from amend_board import build
    from onboarding import pipeline
    from onboarding.pipeline import court_common as cc, folder_guard, send_gate, ws_signing

    try:
        ctx = pipeline.load_context(link.matter_id)
    except pipeline.PipelineError as exc:
        raise Refused(str(exc)) from exc
    address = (ctx.email or "").strip()
    if "@" not in address:
        raise Refused("the client has no email address on record")
    try:
        folder_guard.stop_if_billed(link.matter_id, ctx.folder_path)
    except folder_guard.FolderStop as exc:
        raise Refused(str(exc)) from exc
    mail = mail or graph_mail_client_from_env()
    loa_link = ws_signing.loa_state(ctx)[1] if signing.loa.state == "pending" else ""
    try:
        ws_link = build._ws_sign_url(ctx)[0] if slot == "sign" else ""
    except Exception:
        ws_link = ""
    page = page_link(mail, address, link.emailed_hashes()) if slot == "amend" else ""
    needed = {"loa": loa_link, "sign": ws_link, "amend": page}[slot]
    if not needed:
        raise Refused(f"no link to put in the {slot} nudge")
    words = wording(slot, signing, loa_first=signing.loa.state == "signed", ws_first=signing.ws.state == "signed", loa_link=loa_link, ws_link=ws_link, page_link=page)
    first = (ctx.client_name.split() or [""])[0].title()
    auto = send_gate.enabled(link.matter_id, db_path=db_path)
    made = cc.make_draft(
        ctx, subject=words["subject"], html_body=render(first, words), to=[address], files=[], source=SOURCE,
        auto_send=auto, watch_step=STEP, watch_round=0, mail_class=MAIL_CLASS,
    )
    draft_id = str((made or {}).get("id") or "")
    if draft_id:
        try:
            from graph_mail_safe_ops import retire_ai_drafts

            retire_ai_drafts(cc.mail_client(), recipient=address, subjects=REMINDER_SUBJECTS, keep_id=draft_id)
        except Exception:
            pass
    if auto and draft_id:
        send_gate.arm_if_enabled(link.matter_id, STEP, draft_id, MAIL_CLASS, [address], db_path=db_path)
    unsigned_flag.mark(link.matter_id, ops_path=db_path)
    try:
        how = "armed to send itself" if auto else "a draft for a person to send (Case flow is on Manual for this client)"
        pipeline.log_event(
            link.matter_id, STEP, "ok", f"Nudge ({slot}): an hour after the client stopped, so an email was made, {how}.", BY,
            "auto" if auto else "manual", db_path=db_path, instance="board-" + slot,
        )
    except Exception:
        pass
    return draft_id




def candidates(conn: Any, now: dt.datetime) -> list[Link]:
    seen: set[str] = set()
    out: list[Link] = []
    for token_hash, matter_id, state, created_at in conn.execute("SELECT token_hash, matter_id, state, created_at FROM links ORDER BY created_at DESC"):
        if matter_id in seen:
            continue
        seen.add(matter_id)
        made = _when(created_at)
        if state not in (store.LIVE, store.SIGNED) or made is None or now - made > WINDOW:
            continue
        events = {name: first for name, first in conn.execute("SELECT name, MIN(at) FROM events WHERE token_hash = ? GROUP BY name", (token_hash,))}
        marks = ",".join("?" for _ in EDIT_EVENTS)
        (last_edit,) = conn.execute(f"SELECT MAX(at) FROM events WHERE token_hash = ? AND name IN ({marks})", (token_hash, *EDIT_EVENTS)).fetchone()
        page = conn.execute("SELECT page_hash FROM pages WHERE current_link_hash = ? LIMIT 1", (token_hash,)).fetchone()
        out.append(Link(token_hash, str(matter_id), state, created_at, events, str(last_edit or ""), str(page[0]) if page else ""))
    return out


def retire_reminders(matter_id: str) -> dict[str, int]:
    try:
        from graph_mail_safe_ops import retire_ai_drafts
        from onboarding import pipeline
        from onboarding.pipeline import court_common as cc

        email = str(pipeline.load_context(str(matter_id)).email or "")
        return retire_ai_drafts(cc.mail_client(), recipient=email, subjects=REMINDER_SUBJECTS) if email else {}
    except Exception:
        return {}


def run(*, now: dt.datetime | None = None, db_path: Any = None, store_db: Any = None, read: Any = None, maker: Any = None, ops: Any = None) -> dict[str, Any]:
    import ops_db
    from onboarding import pipeline
    from onboarding.pipeline import signing_state

    now = now or dt.datetime.now(dt.timezone.utc)
    read = read or (lambda matter_id: signing_state.read_and_file(pipeline.load_context(matter_id)))
    maker = maker or make
    report: dict[str, Any] = {"checked": 0, "made": [], "refused": 0, "failed": 0, "cleared": []}
    sconn = links.open_store(store_db)
    try:
        todo = candidates(sconn, now)
    finally:
        sconn.close()
    with (ops or ops_db.connect(db_path)) as conn:
        for link in todo:
            report["checked"] += 1
            try:
                signing = read(link.matter_id)
                slots = due_slots(now, link, signing, claimed(conn, link))
            except Exception:
                report["failed"] += 1
                continue
            for slot in slots:
                if not claim(conn, link, slot, now):
                    continue
                try:
                    draft_id = maker(link, slot, signing, db_path=db_path)
                    settle(conn, link, slot, draft_id=draft_id)
                    report["made"].append(slot)
                except Refused as exc:
                    settle(conn, link, slot, note=f"refused: {exc}")
                    report["refused"] += 1
                except Exception as exc:
                    settle(conn, link, slot, release=True)
                    report["failed"] += 1
                    print(f"  nudge {slot} failed: {type(exc).__name__}", file=sys.stderr)
        from onboarding.pipeline import board_sink

        marked = unsigned_flag.flagged(conn)
        finished = board_sink.finished_ids(marked, db_path=db_path)
        for matter_id in marked:
            if matter_id in finished:
                unsigned_flag.clear(matter_id, ops_path=db_path)
                report["cleared"].append(matter_id)
                continue
            try:
                signing = read(matter_id)
                if signing.case != "unknown" and unsigned_flag.sync(matter_id, signing, ops_path=db_path) and signing.case == "both":
                    report["cleared"].append(matter_id)
                    retire_reminders(matter_id)
            except Exception:
                continue
    return report


if __name__ == "__main__":
    import json

    print(json.dumps(run()))
