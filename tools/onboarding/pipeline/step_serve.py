from __future__ import annotations

import html
import re
from typing import Any

import firm_profile

from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, NOT_NEEDED, Context, events, result, step_ref
from onboarding.pipeline import court_common as cc
from onboarding.pipeline import given_facts
from onboarding.pipeline import hearings

STEP = "serve"
TEMPLATE = "order-to-process-server.eml"
POLICE_LINE = "<div>Please also lodge with the police.</div>\n<div><br></div>\n"


REQUIRED_INSTANCE = "service_required"


def required_mark(ctx: Context, *, db_path: Any = None) -> dict[str, Any] | None:
    return next(
        (e for e in events(ctx.matter_id, limit=2000, db_path=db_path) if e["step"] == STEP and e.get("instance") == REQUIRED_INSTANCE),
        None,
    )


def required(ctx: Context, *, db_path: Any = None) -> str:
    mark = required_mark(ctx, db_path=db_path)
    if mark:
        return f"marked required by {mark.get('by') or 'a person'}"
    if cc.needs_fl401(cc.order_codes(ctx)) and not dispensed(ctx):
        return "the order is a family-law (FL401) order"
    return ""


_DISPENSED_RE = re.compile(
    r"personal service (?:of (?:this|the) (?:\w+[ -]){0,3}order )?(?:on the respondent )?(?:(?:is|be|was|has been|shall be) )?(?:hereby )?(?:dispensed with|not required)", re.I
)


def dispensed(ctx: Context) -> bool:

    def read() -> bool:
        from onboarding.pipeline import step_client_papers as scp

        orders = [p for p in cc.court_documents(ctx) if scp.is_order(p.rsplit("/", 1)[-1])]
        return bool(orders) and all(_DISPENSED_RE.search(" ".join(cc.file_text(ctx, p).split())) for p in orders)

    return ctx.cached("serve-dispensed", read)


def server() -> str:
    return firm_profile.load_profile().process_server.name


def draft_source() -> str:
    return "caseflow-serve-" + firm_profile.load_profile().process_server.referral_partner.replace("-", "")


def recipient() -> str:
    from agents.order_intake import DEFAULT_PROCESS_SERVER_EMAIL

    return DEFAULT_PROCESS_SERVER_EMAIL


def drafted(ctx: Context) -> dict[str, Any] | None:
    return next((e for e in events(ctx.matter_id, limit=1000) if e["step"] == STEP and e["status"] == "ok"), None)


def court_reply_filed(ctx: Context) -> bool:
    from onboarding.pipeline import step_court_reply

    return bool(cc.triggers(ctx, "court_reply", include_consumed=True) and not step_court_reply.pending(ctx)) or bool(
        cc.handled(ctx, step_court_reply.STEP)
    )


def refusal_only(ctx: Context) -> bool:
    from onboarding.pipeline import step_client_papers as scp

    orders = [p for p in cc.court_documents(ctx) if scp.is_order(p.rsplit("/", 1)[-1])]
    if not orders or not all(cc.is_refusal_order(ctx, p) for p in orders):
        return False
    hearing = scp._hearing_row(ctx)
    return not (hearing and not hearings.is_ex_parte(hearing))


def left_out(ctx: Context, date: str = "", time: str = "") -> dict[str, str]:
    out = {}
    if not cc.court_case_number(ctx):
        out["CASE_REF"] = "the court case number"
    if not date:
        out["HEARING_DATE"] = "the hearing date"
    if not time:
        out["HEARING_TIME"] = "the hearing time"
    return out


def build(
    ctx: Context, *, to: str, names: list[str], template: str = TEMPLATE, extra: dict[str, str] | None = None, date: str = "", time: str = ""
) -> tuple[str, str, list[str]]:
    codes = cc.order_codes(ctx)
    subject, body = cc.load_template(template)
    missing = left_out(ctx, date, time)
    if template != TEMPLATE:
        missing = {k: v for k, v in missing.items() if k == "CASE_REF"}
    body = cc.drop_lines(body, missing)
    if not cc.needs_fl401(codes):
        body = body.replace(POLICE_LINE, "")
    body = cc.enclosed_list(body, [cc.enclosure_label(n, codes) for n in names])
    if "CASE_REF" in missing:
        subject = subject.replace("{{CASE_REF}} || ", "")
    try:
        hearing = hearings.next_hearing(ctx)
    except Exception:
        hearing = None
    numbers = cc.case_numbers(ctx, hearing, cc.court_case_number(ctx))
    values = {
        "CASE_REF": cc.case_heading(numbers),
        "CASE_NAME": cc.case_name(ctx),
        "HEARING_DATE": date,
        "HEARING_TIME": time,
        "ORDERS": cc.order_phrase(codes),
        "PROCESS_SERVER_EMAIL": to,
        "RECIPIENT_EMAIL": to,
        **(extra or {}),
    }
    raw = {k: v for k, v in values.items() if k.endswith("_HTML")}
    for marker, value in raw.items():
        body = body.replace("{{" + marker + "}}", value)
    body = cc.fill(body, {k: v for k, v in values.items() if k not in raw}, escape=True)
    subject = cc.fill(subject, {**{k: v for k, v in values.items() if k not in raw}, "CASE_REF": cc.case_heading(numbers, subject=True)}, escape=False)
    return subject, body, list(missing.values())


_ORDER_BY_CODE = re.compile(r"(?<![a-z0-9])(?:nmo|oo|pso|cao|sio|c21|c43)(?![a-z0-9])", re.I)
_OUR_FORM = re.compile(r"(?<![a-z0-9])(?:fl\s*40[12]|c100|c1a|ws)(?![0-9a-z])|notice|statement|application", re.I)


def served_orders(ctx: Context, paths: list[str]) -> str:
    from onboarding.pipeline import orders_made
    from onboarding.pipeline import step_client_papers as scp

    by_code = [p for p in paths if _ORDER_BY_CODE.search(p.rsplit("/", 1)[-1]) and not scp.is_order(p.rsplit("/", 1)[-1]) and not _OUR_FORM.search(p.rsplit("/", 1)[-1])]
    label = orders_made.phrase([*scp.order_texts(ctx, paths), *(cc.file_text(ctx, p) for p in by_code)], cc.order_codes(ctx))
    return label[0].upper() + label[1:]


def respondent_block(details: dict[str, str]) -> str:
    lines = [details["name"], f"Date of birth: {details['dob']}" if details.get("dob") else "", details["address"]]
    if details.get("phone"):
        lines.append(f"Phone: {details['phone']}")
    return "<br>".join(html.escape(line) for line in lines if line)


def _ready_as_given(ctx: Context, given: given_facts.Given) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    c8 = [p.rsplit("/", 1)[-1] for p in given.papers if cc.is_c8(p.rsplit("/", 1)[-1])]
    if c8:
        return result("attention", f"A C8 never goes to anyone serving the respondent: {', '.join(c8)}.", can_run=False, actor=ACTOR_YOU), {}
    if not cc.case_name(ctx):
        return result("attention", "The respondent is not recorded on the matter.", can_run=False, actor=ACTOR_YOU), {}
    details = {**cc.respondent_details(ctx), **given.respondent}
    if not details["name"] or not details["address"]:
        return result("attention", "The respondent's name and address are needed: give --respondent-address.", can_run=False, actor=ACTOR_YOU), {}
    return None, {"paths": list(given.papers), "details": details, "date": hearings.long_date(given.hearing()), "source": "given", "time": given.hearing_time}


def _ready(ctx: Context) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    given = given_facts.current()
    if given:
        return _ready_as_given(ctx, given)
    if not court_reply_filed(ctx):
        return result("blocked", f"Waiting for the court's reply to be filed ({step_ref('court_reply')}).", can_run=False, actor=ACTOR_FLOW), {}
    if not cc.case_name(ctx):
        return result("attention", "The respondent is not recorded on the matter.", can_run=False, actor=ACTOR_YOU), {}
    if refusal_only(ctx):
        return result(
            "blocked",
            "Waiting for an order or an on-notice hearing: the court's only order is a refusal of the without-notice application, so there is nothing to serve yet.",
            can_run=False,
            actor=ACTOR_FLOW,
        ), {}
    paths, missing = cc.served_documents(ctx)
    if missing:
        return result("blocked", "Waiting for: " + "; ".join(missing) + ".", can_run=False, actor=ACTOR_YOU), {}
    details = ctx.cached("respondent-details", lambda: cc.respondent_details(ctx))
    if not details["name"] or not details["address"]:
        return result(
            "attention",
            "The respondent's name and address are needed to serve them, and the matter does not give both.",
            ["Record the respondent's address on the matter, then look again."],
            can_run=False,
            actor=ACTOR_YOU,
        ), {}
    date, source, why = hearings.chosen_hearing(ctx)
    if not date:
        return result(
            "attention",
            f"{why} The hearing date in the email to {server()} is never guessed.",
            ["Record the hearing on the hearing calendar, then look again."],
            can_run=False,
            actor=ACTOR_YOU,
        ), {}
    return None, {"paths": paths, "details": details, "date": date, "source": source, "time": hearings.chosen_time(ctx) if source == "calendar" else ""}


SUBJECT_MARK = "Court Papers for Personal Service"


def sent(ctx: Context) -> list[dict[str, Any]] | None:
    name = cc.case_name(ctx)
    if not name:
        return []
    forms = cc.case_name_forms(ctx)
    return cc.sent_matching(ctx, forms, subject_has=[f"{SUBJECT_MARK} | {form}" for form in forms], to=recipient())


def auto_blocker(ctx: Context) -> str:
    if sent(ctx) is None:
        return f"the sent folder could not be read, so it is not known whether the email to {server()} has already gone."
    return ""


def status(ctx: Context) -> dict[str, Any]:
    made = drafted(ctx)
    gone = sent(ctx)
    if gone:
        when = str(gone[0].get("sentDateTime") or "")[:10] or "an unknown date"
        view = result(
            "done",
            f"The email to {server()} was sent on {when}.",
            can_run=False,
            links=[{"label": "Open the sent email in Outlook", "url": str(gone[0].get("webLink") or "")}],
        )
        return view if made else {**view, "outside": "found"}
    if made:
        return result(
            "attention",
            f"The email to {server()} is drafted. Review it in Drafts and send it.",
            [
                f"Drafted at {str(made.get('created_utc') or '')[:16].replace('T', ' ')} UTC. It is not drafted again.",
                "Done once it is in the sent folder." if gone is not None else "The sent folder could not be read just now.",
            ],
            can_run=False,
            actor=ACTOR_YOU,
        )
    why = required(ctx)
    if not why:
        return result(
            NOT_NEEDED,
            "Not needed: the order itself says personal service is not required. A person can still mark it required."
            if cc.needs_fl401(cc.order_codes(ctx)) else
            "Not needed: personal service is not marked required. A person marks it when the respondent is to be served personally.",
            can_run=False,
            actor="",
        )
    early, facts = _ready(ctx)
    if early is not None:
        return early
    gaps = left_out(ctx, facts["date"], facts["time"])
    from_folder = facts["source"] == "folder"
    where = "the hearing folder" if from_folder else "the hearing calendar"
    detail = [
        f"Personal service applies: {why}.",
        f"To: {recipient()}. Hearing date: {facts['date']} (from {where}).",
        *([hearings.FOLDER_FLAG] if from_folder else []),
        f"Attaches {len(facts['paths'])} documents. A C8 form is never attached.",
        "Nothing is sent.",
    ]
    if gaps:
        detail.append("Not on record, left out of the email for you to add: " + ", ".join(gaps.values()) + ".")
    summary = f"Ready to draft the email to {server()} for service."
    if from_folder:
        summary = f"{summary} {hearings.FOLDER_FLAG}"
    return result("todo", summary, detail, can_run=True, run_label=f"Draft email to {server()}", actor=ACTOR_FLOW)


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    from documents.placeholder_check import PlaceholderInDraft

    if drafted(ctx):
        return {"ok": False, "summary": f"The email to {server()} was drafted once already. Nothing was made."}
    if sent(ctx):
        return {"ok": False, "summary": f"The email to {server()} is already in the sent folder. Nothing was made."}
    if not given_facts.current() and not required(ctx):
        return {"ok": False, "summary": "Nothing was drafted: personal service is not marked required."}
    early, facts = _ready(ctx)
    if early is not None:
        return {"ok": False, "summary": f"Nothing was drafted: {early['summary']}"}
    names = [p.rsplit("/", 1)[-1] for p in facts["paths"]]
    to = recipient()
    files = [(name, cc.download(path)) for name, path in zip(names, facts["paths"])]
    refused = cc.wrong_prelim_papers(ctx, facts["paths"], [data for _n, data in files])
    if refused:
        return {"ok": False, "summary": ("Nothing was drafted: " + "; ".join(refused) + ".")[:400]}
    files, held_back = cc.keep_c8_details_back(ctx, files)
    attached = {name for name, _d in files}
    paths = [p for n, p in zip(names, facts["paths"]) if n in attached]
    subject, body, gaps = build(ctx, to=to, names=[n for n in names if n in attached], extra={"RESPONDENT_DETAILS_HTML": respondent_block(facts["details"]), "ORDERS": served_orders(ctx, paths)}, date=facts["date"], time=facts["time"])
    try:
        cc.make_draft(ctx, subject=subject, html_body=body, to=[to], files=files, source=draft_source())
    except PlaceholderInDraft as exc:
        return {"ok": False, "summary": cc.placeholder_refusal(exc)}
    from_folder = facts["source"] == "folder"
    flag = f" {hearings.FOLDER_FLAG}" if from_folder else ""
    tail = f" Add before sending: {', '.join(gaps)}." if gaps else ""
    return {
        "ok": True,
        "summary": f"Email to {server()} drafted with {len(files)} documents to serve and the hearing date {facts['date']}.{flag} Find it in Drafts, marked AI DRAFTED. Nothing was sent.{tail}{' ' + held_back if held_back else ''}"[:600],
    }
