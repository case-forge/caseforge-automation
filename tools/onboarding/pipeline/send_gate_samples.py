from __future__ import annotations

import datetime as dt
import html
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterable

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from atomic_json import atomic_write_json
from london_time import london_today
from onboarding.pipeline import court_common as cc

CLIENT, RESPONDENT = "Jane Sample", "John Example"
CASE_REF, CASE_NAME = "ZZ00F00001", f"{CLIENT} v {RESPONDENT}"
COURT, COURT_ADDRESS = "Family Court at Sampletown", "1 Sample Street, Sampletown, AB1 2CD"
CLIENT_TO, COURT_TO, CHAMBERS_TO, SERVER_TO = "jane.sample@example.com", "family@court.example", "clerks@chambers.example", "process.server@example.com"
LINK = "https://example.com/sample-link"
ORDERS = "Non-Molestation Order"
CTX = SimpleNamespace(client_name=CLIENT, surname="Sample", respondent=RESPONDENT, email=CLIENT_TO, company_reference="", matter_id="0", order_text=ORDERS)

Sample = tuple[str, str, str, str, list[str]]


def _day(days: int) -> dt.date:
    day = london_today() + dt.timedelta(days=days)
    while day.weekday() > 4:
        day += dt.timedelta(days=1 if days > 0 else -1)
    return day


def _values() -> dict[str, str]:
    from onboarding.pipeline import pba_authority

    hearing, filed = _day(21), _day(-14)
    return {
        "CASE_REF": CASE_REF, "COURT_NUMBER": CASE_REF, "CASE_REFERENCE": CASE_REF, "CASE_NAME": CASE_NAME,
        "CLIENT_NAME": CLIENT, "CLIENT_FIRST_NAME": "Jane", "CLIENT_SALUTATION": "Jane",
        "APPLICANT_FULL_NAME": CLIENT, "RESPONDENT_FULL_NAME": RESPONDENT, "RESPONDENT_SERVED": RESPONDENT,
        "HEARING_DATE": cc.long_day(hearing), "NEXT_DATE": cc.long_day(hearing), "HEARING_DATE_LONG": cc.long_day(hearing),
        "HEARING_DATE_BLOCK": cc.long_day(hearing), "HEARING_DAY": f"{hearing:%d.%m.%Y}", "HEARING_TIME": "10:00", "NEXT_TIME": "10:00",
        "FILED_DATE": cc.long_day(filed), "ORDER_DATE": cc.long_day(filed), "ORDER_EXPIRY": cc.long_day(_day(365)),
        "COURT_NAME": cc.court_in_a_sentence(COURT), "COURT_ADDRESS": COURT_ADDRESS, "NEXT_COURT": cc.court_in_a_sentence(COURT), "NEXT_ADDRESS": COURT_ADDRESS,
        "ORDERS": ORDERS, "ORDER_NAME": ORDERS, "COUNSEL_NAME": "Ms Counsel", "HEARING_LABEL": f"{ORDERS} - Return Hearing",
        "HEARING_STAGE": "hearing", "HEARING_TYPE_ARTICLE": "a", "HEARING_TYPE_NAME": "return hearing",
        **pba_authority.values(CTX), "OUR_REFERENCE": "SAMPLE/0001", "PARTIES": CASE_NAME,
    }


def _filled(template: str, *, blocks: dict[str, str] | None = None, extra: dict[str, str] | None = None, enclosed: Iterable[str] = ()) -> tuple[str, str]:
    subject, body = cc.load_template(template)
    if enclosed:
        body = cc.enclosed_list(body, enclosed)
    for marker, block in (blocks or {}).items():
        body = body.replace("{{" + marker + "}}", block)
    values = {**_values(), **(extra or {})}
    return cc.fill(subject, values, escape=False), cc.fill(body, values, escape=True)



def _new_client_pack() -> list[Sample]:
    from onboarding import new_client_pack as ncp

    out = []
    for words, extra in (("Forms only", ()), ("With opponent form", ("respondent",)), ("With both extra forms", ("respondent", "legal-aid"))):
        made = ncp.build_draft_payload("ncf-loa", client_name=CLIENT, client_email=CLIENT_TO, signing_url=LINK, extra_links=[(k, LINK) for k in extra])
        out.append((words, CLIENT_TO, made["subject"], made["body"]["content"], []))
    return out


def _page_email(template: str, *, loa_pending: bool = True) -> tuple[str, str]:
    from amend_board import build, links
    from onboarding.pipeline import step_email

    ends = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=links.DEFAULT_TTL_DAYS)
    made = step_email.build_payload(
        step_email.AUTO_VARIANT, client_name=CLIENT, client_email=CLIENT_TO, order_text=ORDERS, signing_url=LINK, ws_signing_url=LINK, attachments=[],
        template=template, fill=build.amend_fill(build.PAGE_BASE + "sample", f"{ends:%Y-%m-%dT%H:%M:%SZ}", links.DEFAULT_TTL_DAYS, loa_pending=loa_pending, sign_url=LINK, loa_url=LINK if loa_pending else ""),
    )
    return made["subject"], made["body"]["content"]


_STATEMENT = ["WS.SAMPLE.docx", "WS.SAMPLE.pdf"]


def _statement_first() -> list[Sample]:
    from onboarding.pipeline import step_email

    return [("", CLIENT_TO, *_page_email(step_email.AMEND_PAGE_TEMPLATE), _STATEMENT)]


def _statement_signing() -> list[Sample]:
    from onboarding.pipeline import ws_signing

    return [
        (words, CLIENT_TO, *ws_signing.email(CTX, LINK, loa, LINK), _STATEMENT)
        for words, loa in (("Letter of authority signed", ws_signing.LOA_COMPLETED), ("Letter of authority still to sign", ws_signing.LOA_PENDING))
    ]


def _statement_amended() -> list[Sample]:
    from onboarding.pipeline import step_amend, step_email, ws_signing

    by_hand = step_amend.email(CTX, answers="", questions=0, loa=ws_signing.LOA_COMPLETED, loa_url="", ws_signing_url=LINK)
    return [
        ("From the client's page", CLIENT_TO, *_page_email(step_email.AMENDED_PAGE_TEMPLATE, loa_pending=False), _STATEMENT),
        ("Changes sent by email", CLIENT_TO, *by_hand, _STATEMENT),
    ]


def _signing_reminder() -> list[Sample]:
    from amend_board import hour_nudges
    from onboarding.pipeline import signing_state
    from todos import client_nudge, nudges

    signing = SimpleNamespace(loa=SimpleNamespace(state=signing_state.SIGNED))
    out = []
    for words, slot, known in (
        ("An hour after opening the letter of authority", "loa", {}),
        ("An hour after opening the statement", "sign", {}),
        ("An hour after starting changes", "amend", {}),
    ):
        made = hour_nudges.wording(slot, signing, loa_link=LINK, ws_link=LINK, page_link=LINK, **known)
        out.append((words, CLIENT_TO, made["subject"], hour_nudges.render("Jane", made), []))
    settings = client_nudge.reminder_settings(nudges.load_rules()[1])
    for doc, name in (("client_docs", "documents"), ("witness_statement", "statement")):
        for days in settings.stage_days:
            subject, text = client_nudge.reminder_text(settings, doc, days, "Jane", _day(-days))
            out.append((f"Day {days}, {name}", CLIENT_TO, subject, client_nudge._html(text + "\n\n" + client_nudge.SIGN_OFF), []))
    return out


def _statement_chase() -> list[Sample]:
    from todos import client_nudge, nudges

    subject, text = nudges.chase_text(client_nudge._rules()[client_nudge.STATEMENT_RULE], "Jane", _day(-7), "witness_statement")
    return [("", CLIENT_TO, subject, client_nudge._html(text + "\n\n" + client_nudge.SIGN_OFF), [])]


def _court_chaser() -> list[Sample]:
    return [("", COURT_TO, *_filled("court-chaser-application-not-answered.eml"), [])]


def _court_email() -> list[Sample]:
    out = []
    for path in sorted(cc.TEMPLATES_DIR.glob("*-to-court.eml")) + sorted(cc.TEMPLATES_DIR.glob("*-to-court-c8.eml")):
        if path.name in ("sos-to-court.eml", "bundle-to-court.eml"):
            continue
        base = path.name.removesuffix(".eml").removesuffix("-c8").removesuffix("-to-court")
        words = base.replace("-", " ").capitalize() + (", with C8" if path.stem.endswith("-c8") else "")
        out.append((words, COURT_TO, *_filled(path.name), ["The finished forms, the signed statement, the Notice of Acting and the draft orders"]))
    out.sort(key=lambda s: not s[0].startswith("Family"))
    return out


def _ex_parte(template: str) -> tuple[str, str]:
    day = _day(21)
    subject, body = cc.load_template(template)
    values = {**_values(), "HEARING_DATE": f"{day:%d.%m.%Y}", "HEARING_DATE_LONG": f"{day:%A} {cc.long_day(day)}"}
    return (
        cc.fill(subject, {**values, "HEARING_TIME": "10:00 AM", "CASE_NAME": "SAMPLE -V- EXAMPLE"}, escape=False),
        cc.fill(body, {**values, "HEARING_TIME": "10:00am", "CASE_NAME": f"{CLIENT} -V- {RESPONDENT}".upper()}, escape=True),
    )


def _client_papers() -> list[Sample]:
    from onboarding.pipeline import step_client_papers as scp

    out = []
    for words, mode in (("Order and hearing, in person", "in person"), ("Order and hearing, by video", "video")):
        line, promise = scp._attendance(mode, "")
        blocks = {"HEARING_ATTENDANCE_HTML": html.escape(line)}
        opening = scp.order_opening("District Judge Sample", f"the {COURT}", cc.long_day(_day(-1)))
        subject, body = cc.load_template(scp.TEMPLATE)
        if not promise:
            body = body.replace(" <b><u>{{CVP_LINK_PROMISE}}</u></b>", "")
        for marker, block in blocks.items():
            body = body.replace("{{" + marker + "}}", block)
        values = {**_values(), "CLIENT_NAME": "Jane", "ORDER_OPENING": opening, "CVP_LINK_PROMISE": promise, "ARRIVAL_LINE": scp.arrival_line(mode)}
        subject = subject.replace("{{ORDER_NAME}} || ", "")
        capitals = {"APPLICANT_FULL_NAME": CLIENT.upper(), "RESPONDENT_FULL_NAME": RESPONDENT.upper()}
        out.append((words, CLIENT_TO, cc.fill(subject, values, escape=False), cc.fill(body, {**values, **capitals}, escape=True), ["The order", "The notice of hearing"]))
    out.append(("Without-notice hearing listed", CLIENT_TO, *_ex_parte(scp.EX_PARTE_TEMPLATE), ["The notice of hearing"]))
    return out


def _serve_papers() -> list[Sample]:
    from onboarding.pipeline import step_serve

    person = step_serve.respondent_block({"name": RESPONDENT, "dob": "1 January 1990", "address": "2 Example Road, Sampletown, AB1 2CD", "phone": "07700 900000"})
    papers = ["Non-Molestation Order", "Notice of Hearing", "FL401 Application", "Witness Statement"]
    subject, body = _filled(step_serve.TEMPLATE, blocks={"RESPONDENT_DETAILS_HTML": person}, enclosed=papers, extra={"PROCESS_SERVER_EMAIL": SERVER_TO})
    return [("", SERVER_TO, subject, body, papers)]


def _serve_other() -> list[Sample]:
    from onboarding.pipeline import step_serve_other

    papers = ["Non-Molestation Order", "Notice of Hearing"]
    return [("", "recipient@example.com", *_filled(step_serve_other.TEMPLATE, enclosed=papers, extra={"RECIPIENT_EMAIL": "recipient@example.com"}), papers)]


def _counsel(**extra: str) -> tuple[str, str]:
    from onboarding.pipeline import step_book_counsel

    return _filled(step_book_counsel.TEMPLATE, blocks={"DURATION_HTML": f"<b>{html.escape(cc.duration_phrase(60))}</b>"}, extra={"CHAMBERS_EMAIL": CHAMBERS_TO, **extra})


def _book_counsel() -> list[Sample]:
    return [("", CHAMBERS_TO, *_counsel(), [])]


def _sos_to_court() -> list[Sample]:
    return [("", COURT_TO, *_filled("sos-to-court.eml"), ["SOS 1-1.pdf"])]


def _finished(step: str, to: str) -> list[Sample]:
    from onboarding.pipeline import finished_papers

    files = {"bundle": ["Bundle.pdf"], "brief": ["Brief to Counsel.pdf", "Bundle.pdf"]}[step]
    return [("", to, *_filled(finished_papers.TEMPLATES[step], extra={"CASE_NAME": f"{CLIENT} -V- {RESPONDENT}".upper()}), files)]


def _outcome_letter() -> list[Sample]:
    return [("", CLIENT_TO, *_filled("court-outcome-letter-to-client.eml", extra={"HEARING_DATE": cc.long_day(_day(-2))}), ["Outcome letter.pdf"])]


def _ccl_pack() -> list[Sample]:
    from agents import documenso_envelopes, opening_letter_finalise

    envelope = SimpleNamespace(signing_url=LINK, label="Client Care Letter", title="")
    made = {"SIGNING_LINKS_HTML": documenso_envelopes.signing_links_paragraph_html([envelope])}
    template = Path(opening_letter_finalise.EMAIL_TEMPLATE).name
    return [("", CLIENT_TO, *_filled(template, blocks=made), ["Terms of Business.pdf", "Privacy Notice.pdf"])]


def _legal_aid() -> list[Sample]:
    from onboarding.pipeline import legal_aid_declaration

    return [("", CLIENT_TO, *legal_aid_declaration.email_body(CLIENT, LINK), [])]


def _hearing_request() -> list[Sample]:
    from hearing_calendar import hearing_requests as hr

    hearing = {"hearing_date": _day(21).isoformat(), "hearing_time": "10:00", "case_ref": CASE_REF}
    out = []
    for words, kind, form in (("Vacate, family (FP2)", "vacation", "FP2"), ("Vacate, children (C2)", "vacation", "C2"), ("Remote hearing, family (FP2)", "hybrid", "FP2"), ("Remote hearing, children (C2)", "hybrid", "C2")):
        reason = hr.stock_reasons(kind, hearing["hearing_date"])[0]["text"]
        out.append((words, COURT_TO, *hr.build_draft(hearing, kind=kind, form=form, reasons=[reason], case_name=CASE_NAME, our_reference="SAMPLE/0001"), [f"{form} Application", "Draft Order"]))
    return out


def _task_email() -> list[Sample]:
    from todos import todo_email

    title = "Documents for your hearing"
    return [("", CLIENT_TO, title, todo_email.build_body(title, CLIENT), [])]


def _switchboard() -> list[Sample]:
    from mail_intake import switchboard_reply as sw

    hearing = {"hearing_date": _day(21).isoformat(), "hearing_time": "10:00", "court": COURT, "mode": "video", "join_url": LINK}
    out = []
    for words, codes in (("When is my hearing", ["6"]), ("Which court", ["3"]), ("The link to join", ["7"])):
        parts = sw.paragraphs(codes, hearing)
        if parts:
            out.append((words, CLIENT_TO, "Re: the client's own subject", sw.body_html("Jane", parts), []))
    return out


MAKERS: dict[str, Callable[[], list[Sample]]] = {
    "new_client_pack": _new_client_pack, "statement_first": _statement_first, "statement_signing": _statement_signing, "statement_amended": _statement_amended,
    "signing_reminder": _signing_reminder, "statement_chase": _statement_chase, "court_chaser": _court_chaser, "court_email": _court_email,
    "client_papers": _client_papers, "serve_papers": _serve_papers, "serve_other": _serve_other, "book_counsel": _book_counsel,
    "counsel_followup": _book_counsel,
    "sos_to_court": _sos_to_court, "bundle_email": lambda: _finished("bundle", COURT_TO), "brief_email": lambda: _finished("brief", CHAMBERS_TO),
    "outcome_letter": _outcome_letter, "ccl_pack": _ccl_pack, "legal_aid_declaration": _legal_aid, "hearing_request": _hearing_request,
    "task_email": _task_email, "switchboard_reply": _switchboard,
}
NO_SAMPLE = ("chat_draft",)


def samples(key: str) -> list[dict[str, Any]]:
    from graph_mail_safe_ops import _prepare_draft_body

    maker = MAKERS.get(key)
    return [
        {"label": label, "to": [to], "subject": subject, "attachments": list(files), "html": _prepare_draft_body(body, "HTML")}
        for label, to, subject, body, files in (maker() if maker else [])
    ]


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0].startswith("-"):
        print("usage: python3 -m onboarding.pipeline.send_gate_samples OUT.json", file=sys.stderr)
        return 2
    atomic_write_json(Path(argv[0]), {key: samples(key) for key in (*MAKERS, *NO_SAMPLE)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
