from __future__ import annotations

import html
import re
from typing import Any

from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, Context, result
from onboarding.pipeline import court_common as cc
from onboarding.pipeline import hearings as hh
from onboarding.pipeline.counsel_proposal import propose as counsel_proposal_from

STEP = "book_counsel"
TEMPLATE = "request-for-counsel.eml"
REPLY_KINDS = ("counsel_accepted", "counsel_rejected")


def wanted(ctx: Context) -> list[dict[str, Any]]:
    return [h for h in hh.upcoming(ctx) if not hh.counsel_booked(h)]


_ASKED_RE = re.compile(r"drafted to (\S+@\S+?)\. Nothing was sent")


def requests(ctx: Context, hearing: dict[str, Any], *, db_path: Any = None) -> list[dict[str, str]]:
    from onboarding.pipeline import events

    key = hh.instance(hearing)
    rows = [e for e in events(ctx.matter_id, limit=2000, db_path=db_path) if e["step"] == STEP and e["status"] == "ok" and e.get("instance") == key]
    out = []
    for e in reversed(rows):
        found = _ASKED_RE.search(str(e.get("summary") or ""))
        out.append({"to": (found.group(1) if found else "").lower(), "at": str(e.get("created_utc") or "")})
    return out


def _domain(address: str) -> str:
    return address.rsplit("@", 1)[-1].strip().lower() if "@" in address else ""


def replies(ctx: Context) -> list[dict[str, str]]:
    return [r for r in _items(ctx) if r["kind"] in REPLY_KINDS]


def _items(ctx: Context) -> list[dict[str, str]]:
    try:
        from vergil import attention_store

        rows = attention_store.list_for_matter(ctx.matter_id, limit=200)
    except Exception:
        return []
    got = [
        {
            "kind": str(r.get("kind") or ""), "at": str(r.get("created_utc") or ""),
            "summary": str(r.get("summary") or ""), "subject": str(r.get("subject") or ""),
            "sender_domain": str(r.get("sender_domain") or ""),
            "counsel_names": str(r.get("counsel_names") or ""), "chambers_name": str(r.get("chambers_name") or ""),
        }
        for r in rows
    ]
    return sorted(got, key=lambda r: r["at"])


def _firm_domains() -> tuple[str, ...]:
    try:
        import firm_profile

        return tuple(d.lower() for d in firm_profile.load_profile().firm_domains)
    except Exception:
        return ()


def chambers_wrote(ctx: Context, asked: list[dict[str, str]]) -> bool:
    if not asked:
        return False
    domain = _domain(asked[-1]["to"])
    if not domain:
        return False
    return any(r["sender_domain"].lower() == domain and r["at"] > asked[-1]["at"] for r in _items(ctx))


def request_sent(ctx: Context, hearing: dict[str, Any]) -> bool:
    asked = requests(ctx, hearing)
    if not asked:
        return False
    firm = _firm_domains()
    return any(
        r["at"] > asked[-1]["at"] and "request for counsel" in r["subject"].lower() and r["sender_domain"].lower() in firm
        for r in _items(ctx)
    )


def reply_state(ctx: Context, hearing: dict[str, Any]) -> str:
    asked = requests(ctx, hearing)
    if not asked:
        return "none"
    since = asked[-1]["at"]
    newer = [r for r in replies(ctx) if r["at"] > since]
    if _standing_acceptance([r for r in replies(ctx) if r["at"] > asked[0]["at"]]):
        return "accepted"
    if newer:
        return newer[-1]["kind"].replace("counsel_", "")
    return "replied" if chambers_wrote(ctx, asked) else "waiting"


def _standing_acceptance(newer: list[dict[str, str]]) -> dict[str, str] | None:
    for reply in reversed(newer):
        if reply["kind"] != "counsel_accepted":
            continue
        domain = str(reply.get("sender_domain") or "").lower()
        withdrawn = any(r["kind"] == "counsel_rejected" and r["at"] > reply["at"] and domain and str(r.get("sender_domain") or "").lower() == domain for r in newer)
        if not withdrawn:
            return reply
    return None


def accepted_reply(ctx: Context, hearing: dict[str, Any]) -> dict[str, str] | None:
    asked = requests(ctx, hearing)
    if asked:
        return _standing_acceptance([r for r in replies(ctx) if r["at"] > asked[0]["at"]])
    return _booked_by_a_person(ctx, hearing)


def _sure(hearing: dict[str, Any]) -> bool:
    return str(hearing.get("review_state") or "ok").strip().lower() != "needs_review"


def _booked_by_a_person(ctx: Context, hearing: dict[str, Any]) -> dict[str, str] | None:
    sure = [h for h in hh.upcoming(ctx) if _sure(h)]
    day = hh.date_of(hearing)
    if not sure or sure[0].get("hearing_id") != hearing.get("hearing_id") or not day:
        return None
    before = [h for h in hh.ordered(hh.all_hearings(ctx)) if _sure(h) and hh.date_of(h) and hh.date_of(h) < day]
    since = (hh.last_date_of(before[-1]) or hh.date_of(before[-1])).isoformat() if before else ""
    inside = [r for r in replies(ctx) if since < r["at"][:10] <= day.isoformat()]
    return inside[-1] if inside and inside[-1]["kind"] == "counsel_accepted" else None


def parties(ctx: Context) -> frozenset[str]:
    return frozenset(w.lower() for w in (cc.surname_as_written(ctx.client_name), cc.surname_as_written(ctx.respondent)) if w)


def counsel_proposal(ctx: Context, hearing: dict[str, Any]) -> dict[str, Any] | None:
    reply = accepted_reply(ctx, hearing)
    return counsel_proposal_from(reply, parties=parties(ctx)) if reply else None


def _record(hearing_id: int, **kw: Any) -> dict[str, Any]:
    from hearing_calendar import hearing_store

    return hearing_store.record_counsel_from_reply(hearing_id, **kw)


def record_accepted(ctx: Context, hearing: dict[str, Any]) -> dict[str, Any] | None:
    reply = accepted_reply(ctx, hearing)
    proposal = counsel_proposal_from(reply, parties=parties(ctx)) if reply else None
    if not proposal:
        return None
    proposal = {**proposal, "recorded": [], "replaced": {}}
    fields = {k: proposal[k] for k in ("counsel", "chambers") if proposal[k] and proposal[k] != str(hearing.get(k) or "").strip()}
    if proposal.get("unsure") or not fields:
        return proposal
    try:
        out = _record(int(hearing["hearing_id"]), reply_utc=str(reply["at"]), evidence=proposal["evidence"], **fields)
    except Exception:
        return proposal
    row = out.get("hearing") or {}
    for key in ("counsel", "chambers", "review_state", "review_reason"):
        if row.get(key) is not None:
            hearing[key] = row[key]
    hearing["counsel_booked"] = hh.counsel_booked(hearing)
    proposal["recorded"] = list(out.get("recorded") or [])
    proposal["replaced"] = dict(out.get("replaced") or {})
    return proposal


def pending(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    done = cc.handled(ctx, STEP, db_path=db_path)
    return [h for h in wanted(ctx) if hh.instance(h) not in done or reply_state(ctx, h) == "rejected"]


def pending_instances(ctx: Context, *, db_path: Any = None) -> list[str]:
    return [hh.instance(h) for h in pending(ctx, db_path=db_path)]


def chambers_email(hearing: dict[str, Any]) -> tuple[str, str]:
    from counsel.chambers import find_chambers_by_name

    name = " ".join(str(hearing.get("chambers") or "").split())
    if not name:
        return "", "No chambers is recorded on the hearing. Choose one in the calendar."
    found = [c for c in find_chambers_by_name(name) if str(c.get("email") or "").strip()]
    if len(found) != 1:
        return "", f"The chambers \"{name}\" does not match exactly one chambers with an email in the chambers list."
    return str(found[0]["email"]).strip(), ""


def client_postcode(ctx: Context) -> str:
    if str(ctx.postcode or "").strip():
        return str(ctx.postcode).strip()
    try:
        from onboarding.pipeline import step_statement

        return str(step_statement.postcode_check(ctx).get("postcode") or "").strip()
    except Exception:
        return ""


def nearest_chambers(ctx: Context, hearing: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], str]:
    court_text = " ".join(str((hearing or {}).get("court") or "").split())
    postcode = client_postcode(ctx)

    def by_court() -> tuple[list[dict[str, Any]], str]:
        try:
            from counsel.omni_list import load_omni_list
            from counsel.chambers import chambers_near_court, court_for_name

            data = load_omni_list()
            if not data:
                return [], ""
            court = court_for_name(data.get("courts") or [], court_text)
            if not court:
                return [], ""
            return [c for c in chambers_near_court(data, court, count=10) if str(c.get("email") or "").strip()], ""
        except Exception as exc:
            return [], f"The chambers lookup could not be run ({type(exc).__name__})."

    def by_postcode() -> tuple[list[dict[str, Any]], str]:
        try:
            from counsel import omni_list

            found = omni_list.nearest(postcode, courts=1, chambers=10)
        except Exception as exc:
            return [], f"The chambers lookup could not be run ({type(exc).__name__})."
        rows = [c for c in found.get("chambers") or [] if str(c.get("email") or "").strip()]
        return rows, "" if rows else "The list names no chambers with an email."

    if court_text:
        rows, why = ctx.cached(f"nearest-chambers-court:{court_text}", by_court)
        if rows:
            return rows, ""
        if why:
            return [], why
    if postcode:
        return ctx.cached(f"nearest-chambers:{postcode}", by_postcode)
    if court_text:
        return [], f"The hearing's court (\"{court_text}\") is not one the court list knows, and the client's postcode is not on the matter. Choose chambers in the calendar."
    return [], "The hearing has no court on it, and the client's postcode is not on the matter, so the nearest chambers cannot be found. Add the court to the hearing, or choose chambers in the calendar."


def choose(ctx: Context, hearing: dict[str, Any]) -> tuple[str, str, str, str]:
    asked = {r["to"] for r in requests(ctx, hearing)}
    if str(hearing.get("chambers") or "").strip():
        to, why = chambers_email(hearing)
        if to and to.lower() not in asked:
            return to, str(hearing["chambers"]).strip(), "recorded", ""
        if not to and not asked:
            return "", "", "", why
    rows, why = nearest_chambers(ctx, hearing)
    for row in rows:
        email = str(row["email"]).strip()
        if email.lower() not in asked:
            return email, str(row.get("name") or email), "nearest", ""
    return "", "", "", why or "Every nearby chambers the finder names has been asked."


def _order_on_file(ctx: Context) -> bool:
    try:
        from onboarding.pipeline import step_client_papers

        return any(step_client_papers.is_order(path.rsplit("/", 1)[-1]) and not cc.is_refusal_order(ctx, path) for path in cc.court_documents(ctx))
    except Exception:
        return True


_SPELT_OUT = {
    "FHDRA": "first hearing dispute resolution appointment (FHDRA)", "DRA": "dispute resolution appointment (DRA)",
    "IRH": "issues resolution hearing (IRH)", "PTR": "pre-trial review", "CMH": "case management hearing",
}
_NO_KIND_RE = re.compile(
    r"^(?:(?:nmo|non[\s-]*molestation order|prohibited steps order|child arrangements order|occupation order|specific issue order|pso|cao|oo|sio"
    r"|application|appointment|hearing|applicant only|directions? \(.*|not mentioned|urgent|for service)\s*)*$", re.I)


def orders_made_on_file(ctx: Context) -> list[str]:
    from onboarding.pipeline import orders_made, step_client_papers

    try:
        texts = step_client_papers.order_texts(ctx, cc.court_documents(ctx))
        found = {code for text in texts for code in orders_made.made(text)}
    except Exception:
        return []
    return [c for c in cc.order_codes(ctx) if c in found]


def hearing_type_name(hearing: dict[str, Any], ctx: Context | None = None) -> str:
    raw = " ".join(str(hearing.get("hearing_type") or "").split())
    if hh.is_ex_parte(hearing):
        if ctx is None or _order_on_file(ctx):
            return "Return Hearing"
        return "Without Notice (Ex Parte) Hearing"
    notice = "On Notice " if str(hearing.get("notice") or "").strip().lower() == "on notice" else ""
    bare = re.sub(r"(?i)\s*hearing$", "", raw).strip()
    if bare.upper() in _SPELT_OUT:
        return " ".join(w if w.startswith("(") else w[:1].upper() + w[1:] for w in _SPELT_OUT[bare.upper()].split())
    if _NO_KIND_RE.match(bare):
        if not notice:
            return " ".join(w[:1].upper() + w[1:] for w in raw.split()) if raw and "(" not in raw else "hearing"
        return notice + ("Return Hearing" if ctx is not None and orders_made_on_file(ctx) else "Hearing")
    return ("" if re.search(r"(?i)\bfinal\b", raw) else notice) + " ".join(w[:1].upper() + w[1:] for w in raw.split())


def hearing_orders(ctx: Context, hearing: dict[str, Any]) -> list[str]:
    codes = cc.order_codes(ctx)
    ref = str(hearing.get("case_ref") or "").strip().upper()
    held = {kind: number.upper() for kind, number in cc.matter_case_numbers(ctx).items()}
    if len(set(held.values())) == 2 and len(cc.case_numbers(ctx, hearing, ref)) < 2:
        for kind, group in ((cc.CHILDREN_REF, cc.CHILDREN_ORDER_CODES), (cc.FAMILY_REF, cc.FAMILY_ORDER_CODES)):
            if ref and ref == held.get(kind):
                return [c for c in codes if c in group] or codes
    if hearing_type_name(hearing, ctx).endswith("Return Hearing") and re.match(r"[A-Z]{2}\d{2}P", ref):
        made = [c for c in orders_made_on_file(ctx) if c in cc.CHILDREN_ORDER_CODES]
        return made or codes
    return codes


def hearing_type_phrase(hearing: dict[str, Any], ctx: Context | None = None) -> str:
    phrase = " ".join(w if len(w) > 1 and w.isupper() else w.lower() for w in hearing_type_name(hearing, ctx).split())
    return phrase if re.search(r"hearing\b(?:\s*\([^)]*\))?$|\bappointment\b", phrase) else f"{phrase} hearing"


def indefinite_article(phrase: str) -> str:
    return "an" if str(phrase or "").strip()[:1].lower() in "aeiou" else "a"


def hearing_label(ctx: Context, hearing: dict[str, Any]) -> str:
    codes = hearing_orders(ctx, hearing)
    one_kind = not (set(codes) & cc.FAMILY_ORDER_CODES and set(codes) & cc.CHILDREN_ORDER_CODES)
    if one_kind or not cc.hearing_covers_both(hearing):
        return f"{cc.order_phrase(codes)} - {hearing_type_name(hearing, ctx)}"
    kind = "Final Hearing" if hearing.get("is_final") else "Application Hearing"
    notice = "Without Notice" if hh.is_ex_parte(hearing) else "With Notice" if str(hearing.get("notice") or "").strip().lower() == "on notice" else ""
    label = f"{cc.order_phrase(cc.order_codes(ctx))} {kind}"
    return f"{label} - {notice}" if notice else label


_PAPERS_LATER = "Papers will follow once Counsel is confirmed; this availability request is not dependent on a completed bundle or sealed orders."
_INSTRUCTED_BY = "<div>Counsel is instructed by"


def _attendance_line(mode: str) -> str:
    low = str(mode or "").lower()
    if "hybrid" in low:
        return "The hearing is hybrid."
    if "person" in low:
        return "The hearing is to be attended in person."
    if "telephone" in low or "phone" in low:
        return "The hearing is by telephone."
    return "The hearing is by video (CVP)." if any(w in low for w in ("video", "cvp", "remote", "teams")) else ""


def build(ctx: Context, hearing: dict[str, Any], to: str) -> tuple[str, str, list[str]]:
    subject, body = cc.load_template(TEMPLATE)
    case_ref = str(hearing.get("case_ref") or "").strip() or cc.court_case_number(ctx)
    time = str(hearing.get("hearing_time") or "").strip()
    gaps: dict[str, str] = {}
    if not case_ref:
        gaps["CASE_REF"] = "the court case number"
    if not time:
        gaps["HEARING_TIME"] = "the hearing time"
    body = cc.drop_lines(body, gaps)
    if "CASE_REF" in gaps:
        subject = subject.replace("{{CASE_REF}} || ", "")
    if not time:
        subject = subject.replace(" at {{HEARING_TIME}}", "")
    where_name, where_address = cc.hearing_location(ctx, str(hearing.get("hearing_date") or "")[:10])
    if not where_address:
        body = body.replace(", {{COURT_ADDRESS}}", "")
    minutes = cc.hearing_minutes(ctx, hearing)
    if not minutes:
        body = body.replace(" with a time estimate of {{DURATION_HTML}}", "")
        gaps["DURATION"] = "the time estimate"
    else:
        body = body.replace("{{DURATION_HTML}}", "<b>" + html.escape(cc.duration_phrase(minutes)) + "</b>")
    how = _attendance_line(cc.hearing_mode(ctx, hearing))
    if how:
        body = body.replace(_INSTRUCTED_BY, f"<div>{how}</div>\n<div><br></div>\n{_INSTRUCTED_BY}", 1)
    body = body.replace(_PAPERS_LATER, "Bundle to follow.")
    numbers = cc.case_numbers(ctx, hearing, case_ref)
    values = {
        "CHAMBERS_EMAIL": to,
        "CASE_REF": cc.case_heading(numbers),
        "HEARING_DATE": hh.long_date(hearing),
        "HEARING_TIME": time,
        "CASE_NAME": cc.case_name(ctx),
        "CLIENT_NAME": ctx.client_name,
        "HEARING_LABEL": hearing_label(ctx, hearing),
        "HEARING_STAGE": "final hearing" if hearing.get("is_final") else "hearing",
        "HEARING_TYPE_ARTICLE": indefinite_article(hearing_type_phrase(hearing, ctx)),
        "HEARING_TYPE_NAME": hearing_type_phrase(hearing, ctx),
        "COURT_NAME": cc.court_in_a_sentence(where_name or hearing.get("court")),
        "COURT_ADDRESS": where_address,
    }
    subject = cc.fill(subject, {**values, "CASE_REF": cc.case_heading(numbers, subject=True)}, escape=False)
    body = cc.fill(body, values, escape=True)
    return subject, body, list(gaps.values())


def _accepted_detail(proposal: dict[str, Any] | None, hearing: dict[str, Any]) -> list[str]:
    if not proposal:
        return ["Counsel's name and chambers could not be read from the reply."]
    if proposal.get("unsure"):
        return ["The reply names more than one person, so nothing was recorded."]
    chambers = str(hearing.get("chambers") or "").strip()
    lines = [f"Chambers recorded from the reply: {chambers}."] if "chambers" in proposal["recorded"] else []
    return [*lines, "Counsel's name could not be read from the reply."]


def status(ctx: Context) -> dict[str, Any]:
    readings = {hh.instance(h): record_accepted(ctx, h) for h in hh.upcoming(ctx) if accepted_reply(ctx, h)}
    waiting = pending(ctx)
    drafted = [h for h in wanted(ctx) if h not in waiting]
    if not waiting:
        if drafted:
            dates = ", ".join(hh.long_date(h) for h in drafted)
            accepted = [h for h in drafted if reply_state(ctx, h) == "accepted"]
            if accepted:
                proposal = readings.get(hh.instance(accepted[0]))
                detail = _accepted_detail(proposal, accepted[0])
                return result(
                    "attention",
                    f"Counsel accepted the hearing on {dates}. Record counsel's name on the hearing.",
                    detail,
                    counsel_proposal=proposal,
                    can_run=False,
                    actor=ACTOR_YOU,
                    idle=True,
                )
            if any(reply_state(ctx, h) == "replied" for h in drafted):
                return result(
                    "attention",
                    f"Chambers have written back about the hearing on {dates}. Read it and record counsel's name on the hearing.",
                    ["The reply was not read as an acceptance or a refusal, so counsel is not recorded yet."],
                    can_run=False,
                    actor=ACTOR_YOU,
                    idle=True,
                )
            if not all(request_sent(ctx, h) for h in drafted):
                return result(
                    "attention",
                    f"Counsel request drafted for the hearing on {dates}. Send it, then record counsel on the hearing.",
                    ["Nothing is waiting on chambers until the request is sent."],
                    can_run=False,
                    actor=ACTOR_YOU,
                    idle=True,
                )
            return result(
                "blocked",
                f"Counsel request sent for the hearing on {dates}. Waiting for chambers' reply.",
                ["Waiting for chambers' reply. A refusal makes the next nearest chambers due."],
                can_run=False,
                actor=ACTOR_YOU,
                idle=True,
            )
        if not hh.upcoming(ctx):
            return result("blocked", hh.no_hearing(ctx), can_run=False, actor=ACTOR_FLOW, idle=True)
        booked = ["Counsel recorded from chambers' accepted reply."] if any(r and "counsel" in r["recorded"] for r in readings.values()) else []
        return result("done", "Counsel is booked for every listed hearing.", booked, can_run=False, idle=True)
    hearing = waiting[0]
    if not str(hearing.get("court") or "").strip() or not cc.case_name(ctx):
        return result("attention", f"The hearing on {hh.long_date(hearing)} needs its court and the respondent recorded before counsel is asked.", can_run=False, actor=ACTOR_YOU, idle=True)
    to, name, source, why = choose(ctx, hearing)
    if not to:
        return result("attention", f"Choose chambers for the hearing on {hh.long_date(hearing)}.", [why], can_run=False, actor=ACTOR_YOU, idle=True)
    declined = reply_state(ctx, hearing) == "rejected"
    lead = "Chambers declined." if declined else ""
    word = "the nearest chambers, " if source == "nearest" else ""
    return result(
        "todo",
        f"{lead} Ready to ask {word}{name} for counsel for the hearing on {hh.long_date(hearing)}.".strip(),
        [f"To: {to}.", "Nothing is sent."],
        can_run=True,
        run_label="Draft request for counsel",
        actor=ACTOR_FLOW,
    )


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    from documents.placeholder_check import PlaceholderInDraft

    waiting = pending(ctx)
    if not waiting:
        return {"ok": False, "summary": "No hearing is waiting for a request for counsel."}
    hearing = waiting[0]
    if not str(hearing.get("court") or "").strip() or not cc.case_name(ctx):
        return {"ok": False, "summary": "Nothing was drafted: the hearing's court or the respondent is not recorded."}
    to, _name, _source, why = choose(ctx, hearing)
    if not to:
        return {"ok": False, "summary": f"Nothing was drafted: {why}"}
    subject, body, gaps = build(ctx, hearing, to)
    try:
        cc.make_draft(ctx, subject=subject, html_body=body, to=[to], files=[], source="caseflow-book-counsel")
    except PlaceholderInDraft as exc:
        return {"ok": False, "summary": cc.placeholder_refusal(exc)}
    tail = f" Add before sending: {', '.join(gaps)}." if gaps else ""
    return {
        "ok": True,
        "summary": f"Request for counsel for the hearing on {hh.long_date(hearing)} drafted to {to}. Nothing was sent.{tail}"[:300],
        "instance": hh.instance(hearing),
    }
