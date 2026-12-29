from __future__ import annotations

import html
import io
import re
from typing import Any

from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, Context, events, result, step_ref
from onboarding.pipeline import court_common as cc
from onboarding.pipeline import given_facts
from onboarding.pipeline import hearings
from onboarding.pipeline import orders_made

STEP = "client_papers"
TEMPLATE = "order-to-client.eml"
EX_PARTE_TEMPLATE = "ex-parte-hearing-to-client.eml"
SUBJECT_MARKS = ("Hearing on", "Your court papers and hearing date")
SUBJECT_MARK = SUBJECT_MARKS[0]
FOLDER_FLAG = hearings.FOLDER_FLAG
chosen_hearing = hearings.chosen_hearing


def drafted(ctx: Context) -> dict[str, Any] | None:
    return next((e for e in events(ctx.matter_id, limit=1000) if e["step"] == STEP and e["status"] == "ok"), None)


_NOTICE_OF_HEARING_RE = re.compile(r"notice\s*of\s*(?:proceedings|hearing)|fl\s*402", re.I)
_ORDER_RE = re.compile(r"fl\s*404|order", re.I)
_NOT_FOR_CLIENT_RE = re.compile(
    r"fl\s*401|fl\s*415|statement\s*of\s*service|\bsos\b|cover|privacy|safety|leaflet|witness|\bws\b|\bws[._-]|c8", re.I
)


_COURT_REPLY_COPY = re.compile(r"^court reply \d+(?:-\d+)? ", re.I)


def is_notice_of_hearing(name: str) -> bool:
    return bool(_NOTICE_OF_HEARING_RE.search(name)) and not cc.is_notice(name) and not _NOT_FOR_CLIENT_RE.search(name)


def is_order(name: str) -> bool:
    return bool(_ORDER_RE.search(name)) and not _NOTICE_OF_HEARING_RE.search(name) and not cc.is_notice(name) and not _NOT_FOR_CLIENT_RE.search(name)


def papers(ctx: Context) -> list[str]:
    given = given_facts.current()
    held = list(given.papers) if given else cc.court_documents(ctx)
    wanted = [p for p in held if (lambda n: is_notice_of_hearing(n) or is_order(n))(p.rsplit("/", 1)[-1])]
    wanted = [p for p in wanted if not (is_order(p.rsplit("/", 1)[-1]) and cc.is_refusal_order(ctx, p))]
    seen: set[str] = set()
    out = []
    for path in sorted(wanted, key=lambda p: bool(_COURT_REPLY_COPY.match(p.rsplit("/", 1)[-1]))):
        key = _COURT_REPLY_COPY.sub("", path.rsplit("/", 1)[-1]).lower()
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def missing_papers(found: list[str]) -> list[str]:
    names = [p.rsplit("/", 1)[-1] for p in found]
    if any(is_notice_of_hearing(n) or is_order(n) for n in names):
        return []
    return ["order or notice of hearing"]


def sent(ctx: Context) -> list[dict[str, Any]] | None:
    if not ctx.email:
        return []
    return cc.sent_matching(ctx, ctx.surname or ctx.client_name, subject_has=SUBJECT_MARKS, to=ctx.email)


def auto_blocker(ctx: Context) -> str:
    if sent(ctx) is None:
        return "the sent folder could not be read, so it is not known whether the papers have already gone to the client."
    return ""


def _address_problem(ctx: Context) -> str:
    from onboarding.pipeline import step_email

    if not ctx.email:
        return "The client's email address is not on the matter."
    return ""


def _address_warning(ctx: Context) -> str:
    from onboarding.pipeline import step_email

    warning = step_email.address_warning(ctx)
    return f" Check the address before sending: {warning}" if warning else ""


def _hearing_row(ctx: Context) -> dict[str, Any] | None:
    try:
        return hearings.next_hearing(ctx)
    except Exception:
        return None


def ex_parte_without_order(ctx: Context, found: list[str]) -> bool:
    if any(is_order(path.rsplit("/", 1)[-1]) for path in found):
        return False
    hearing = _hearing_row(ctx)
    return bool(hearing) and hearings.is_ex_parte(hearing)


def _court_words(value: Any) -> str:
    text = " ".join(str(value or "").split())
    if not text or text != text.upper():
        return text
    small = {"at", "of", "the", "and", "in"}
    return " ".join(w.lower() if i and w.lower() in small else w.capitalize() for i, w in enumerate(text.split(" ")))


def _ready_as_given(ctx: Context, given: given_facts.Given) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    found = papers(ctx)
    problem = _address_problem(ctx) or ("" if cc.case_name(ctx) else "The respondent is not recorded on the matter.")
    if not found:
        problem = "None of the files given is an order or a notice of hearing by its name."
    if problem:
        return result("attention", problem, can_run=False, actor=ACTOR_YOU), {}
    hearing = given.hearing()
    return None, {"paths": found, "hearing": hearing, "date": hearings.long_date(hearing), "ex_parte": False}


def _ready(ctx: Context) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    from onboarding.pipeline import step_serve

    given = given_facts.current()
    if given:
        return _ready_as_given(ctx, given)
    if not step_serve.court_reply_filed(ctx):
        return result("blocked", f"Waiting for the court's reply to be filed ({step_ref('court_reply')}).", can_run=False, actor=ACTOR_FLOW), {}
    court_files = cc.court_documents(ctx)
    found = papers(ctx) if court_files else []
    ex_parte = ex_parte_without_order(ctx, found)
    if not court_files and not ex_parte:
        return result("blocked", f"Waiting for the court's papers in a Court-Orders folder ({step_ref('court_reply')}).", can_run=False, actor=ACTOR_YOU), {}
    lacking = missing_papers(found)
    if lacking and not ex_parte:
        return result(
            "attention",
            "The client is sent only the court's order and notice of hearing, and the Court-Orders folder has no " + " and no ".join(lacking) + ".",
            ["File the missing paper in the Court-Orders folder, then look again. Nothing else the court sent goes to the client."],
            can_run=False,
            actor=ACTOR_YOU,
        ), {}
    date, source, why = chosen_hearing(ctx)
    if not date:
        return result(
            "attention",
            f"{why} The client is never given a guessed date.",
            ["Record the hearing on the hearing calendar, then look again."],
            can_run=False,
            actor=ACTOR_YOU,
        ), {}
    hearing = _hearing_row(ctx) if source == "calendar" else None
    if hearing is None:
        return result(
            "attention",
            f"The hearing on {date} is known only from its folder, so its court and time are not on record, and the client's email states them.",
            ["Record the hearing's court and time on the hearing calendar, then look again. Nothing is guessed."],
            can_run=False,
            actor=ACTOR_YOU,
        ), {}
    gaps = [word for word, key in (("the court", "court"), ("the time", "hearing_time")) if not hearing.get(key)]
    if gaps:
        return result(
            "attention",
            f"The hearing on {date} has no {' or '.join(gaps)} on the hearing calendar, and the client's email states them.",
            ["Record the hearing's court and time on the hearing calendar, then look again. Nothing is guessed."],
            can_run=False,
            actor=ACTOR_YOU,
        ), {}
    if not cc.case_name(ctx):
        return result("attention", "The respondent is not recorded on the matter.", can_run=False, actor=ACTOR_YOU), {}
    problem = _address_problem(ctx)
    if problem:
        return result("attention", problem, can_run=False, actor=ACTOR_YOU), {}
    return None, {"paths": found, "date": date, "source": source, "hearing": hearing, "ex_parte": ex_parte}


_MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
_DATE = rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTHS})\s+(\d{{4}})"
_MADE_RE = re.compile(rf"(?:order\s+made\s+on|made\s+on|date\s+of\s+order)[:\s]+{_DATE}", re.I)
_EXPIRY_RE = re.compile(rf"(?:remains?\s+in\s+force|in\s+force|expires?)\s+(?:until|on)[:\s]+{_DATE}", re.I)


def _say(match: "re.Match[str]") -> str:
    return f"{int(match.group(1))} {match.group(2).capitalize()} {match.group(3)}"


def order_dates(text: str) -> tuple[str, str]:
    made, expiry = _MADE_RE.search(text or ""), _EXPIRY_RE.search(text or "")
    return (_say(made) if made else "", _say(expiry) if expiry else "")


_JUDGE_RE = re.compile(
    r"(?:Before|Ordered\s+by)\s+((?:Deputy\s+)?(?:District|Circuit|High\s+Court)\s+Judge\s+[A-Z][\w'’-]+(?:\s+[A-Z][\w'’-]+)?"
    r"|(?:Mr|Mrs|Ms|Miss)\s+Justice\s+[A-Z][\w'’-]+|Recorder\s+[A-Z][\w'’-]+(?:\s+[A-Z][\w'’-]+)?|(?:His|Her)\s+Honour\s+Judge\s+[A-Z][\w'’-]+)"
)
_COURT_RE = re.compile(
    r"(?i:In\s+the\s+Family\s+Court(?:\s+sitting)?\s+at)\s+([A-Za-z][A-Za-z'’-]*(?:[ \t]+[A-Za-z][A-Za-z'’-]*){0,2}?)"
    r"(?=[ \t]+(?i:Case|Number|Order|Family|Before|Sitting|Judge|District|Date|Dated|On|No)\b|[ \t]*(?:[,.:\r\n]|$))"
)
_HELD_RE = re.compile(rf"(?:sitting\b[^.]{{0,60}}?\bon|Ordered\s+by\b[^.]{{0,60}}?\bon)\s+{_DATE}", re.I)


def order_hearing(text: str) -> tuple[str, str, str]:
    judge = _JUDGE_RE.search(text or "")
    court = _COURT_RE.search(text or "")
    held = _HELD_RE.search(text or "")
    place = " ".join(court.group(1).split()) if court else ""
    if place.isupper():
        place = place.title()
    return (
        " ".join(judge.group(1).split()) if judge else "",
        f"the Family Court at {place}" if place else "",
        _say(held) if held else "",
    )


def order_opening(judge: str, court: str, day: str) -> str:
    if not (judge or court or day):
        return "Please find attached"
    parts = ["Following the hearing"] + ([f"before {judge}"] if judge else []) + ([f"at {court}"] if court else []) + ([f"on {day}"] if day else [])
    return " ".join(parts) + ", please find attached"


def _order_text(paths: list[str]) -> str:
    try:
        from pypdf import PdfReader

        for path in paths:
            if is_order(path.rsplit("/", 1)[-1]) and path.lower().endswith(".pdf"):
                reader = PdfReader(io.BytesIO(cc.download(path)))
                return " ".join((page.extract_text() or "") for page in reader.pages[:4])
    except Exception:
        return ""
    return ""


def order_texts(ctx: Context, paths: list[str]) -> list[str]:
    return [cc.file_text(ctx, p) for p in paths if is_order(p.rsplit("/", 1)[-1])]


def refusal_note(ctx: Context) -> str:
    if given_facts.current():
        return ""
    for path in cc.court_documents(ctx):
        name = path.rsplit("/", 1)[-1]
        text = cc.file_text(ctx, path) if is_order(name) else ""
        if not (cc.is_refusal_text(text) or orders_made.declined(text)):
            continue
        limit = orders_made.deadline(text)
        return f"The court did not make the order without notice ({name})" + (f" and gives {limit} to ask for an oral hearing" if limit else "") + ". The email does not say so: tell the client."
    return ""


def _attendance(mode: str, link: str) -> tuple[str, str]:
    low = mode.lower()
    if "in person" in low:
        return "The hearing will be held in person at the court.", ""
    if "telephone" in low:
        return "The hearing will be held by telephone.", ""
    if any(word in low for word in ("video", "remote", "hybrid", "teams", "cvp")):
        line = "The hearing will be held by video link." if "hybrid" not in low else "The hearing will be held partly in person and partly by video link."
        return line, ("" if link else "We will send you the link to join as soon as the court provides it.")
    return "", ""


def arrival_line(mode: str) -> str:
    low = mode.lower()
    remote = any(word in low for word in ("video", "remote", "teams", "cvp", "telephone"))
    if remote and "in person" not in low and "hybrid" not in low:
        return "Please be ready to join before the listed time."
    return "Please arrive at least one hour before the listed time."


def build(ctx: Context, *, hearing: dict[str, Any], paths: list[str]) -> tuple[str, str]:
    from onboarding.pipeline import step_email

    subject, body = cc.load_template(TEMPLATE)
    case_ref = cc.court_case_number(ctx)
    numbers = cc.case_numbers(ctx, hearing, case_ref)
    sides = [side.upper() for side in cc.case_name(ctx).split(" v ")]
    order_text = _order_text(paths)
    made, expiry = order_dates(order_text)
    judge, court_at, held = order_hearing(order_text)
    opening = order_opening("", "", "") if orders_made.on_paper(order_text) else order_opening(judge, court_at, made or held)
    time = str(hearing.get("hearing_time") or "").strip()[:5]
    mode = cc.hearing_mode(ctx, hearing)
    attendance, promise = _attendance(mode, str(hearing.get("join_url") or "").strip())
    where_name, where_address = cc.hearing_location(ctx, str(hearing.get("hearing_date") or "")[:10])
    gaps: list[str] = []
    subject = subject.replace("{{ORDER_NAME}} || ", "")
    if not case_ref:
        gaps.append("COURT_NUMBER")
        subject = subject.replace("{{COURT_NUMBER}} || ", "")
    if not expiry:
        gaps.append("ORDER_EXPIRY")
    body = cc.drop_lines(body, gaps)
    if not attendance:
        body = body.replace("{{HEARING_ATTENDANCE_HTML}} ", "")
    if not where_address:
        body = body.replace(", {{NEXT_ADDRESS}}", "")
    if not promise:
        body = body.replace(" <b><u>{{CVP_LINK_PROMISE}}</u></b>", "")
    values = {
        "CLIENT_NAME": step_email._first_name(ctx.client_name),
        "COURT_NUMBER": cc.case_heading(numbers),
        "APPLICANT_FULL_NAME": sides[0],
        "RESPONDENT_FULL_NAME": sides[1],
        "NEXT_DATE": hearings.long_date(hearing),
        "NEXT_TIME": time,
        "ORDER_NAME": orders_made.phrase(order_texts(ctx, paths), cc.order_codes(ctx)),
        "ORDER_OPENING": opening,
        "ORDER_EXPIRY": expiry,
        "NEXT_COURT": cc.court_in_a_sentence(where_name or _court_words(hearing.get("court"))),
        "ARRIVAL_LINE": arrival_line(mode),
        "NEXT_ADDRESS": where_address,
        "RESPONDENT_SERVED": cc.respondent_served_name(ctx),
        "CVP_LINK_PROMISE": promise,
    }
    body = body.replace("{{HEARING_ATTENDANCE_HTML}}", html.escape(attendance))
    parties = [side.strip() for side in cc.case_name(ctx).split(" v ")]
    subject_values = {**values, "COURT_NUMBER": cc.case_heading(numbers, subject=True), "APPLICANT_FULL_NAME": parties[0], "RESPONDENT_FULL_NAME": parties[1]}
    subject = cc.fill(subject, {k: v for k, v in subject_values.items() if "{{" + k + "}}" in subject}, escape=False)
    body = cc.fill(body, {k: v for k, v in values.items() if "{{" + k + "}}" in body}, escape=True)
    return subject, body


def _ordinal(day: int) -> str:
    return f"{day}{'th' if 11 <= day % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(day % 10, 'th')}"


_MANDATORY = "Please note that your attendance at this hearing is mandatory."


def build_ex_parte(ctx: Context, *, hearing: dict[str, Any]) -> tuple[str, str]:
    import datetime as dt

    from onboarding.pipeline import step_email

    subject, body = cc.load_template(EX_PARTE_TEMPLATE)
    day = hearings.date_of(hearing)
    case_ref = str(hearing.get("case_ref") or "").strip() or cc.court_case_number(ctx)
    sides = [side.strip() for side in cc.case_name(ctx).split(" v ")]
    surnames = [str(ctx.surname or sides[0].split()[-1]).upper(), sides[1].split()[-1].upper()]
    clock = ""
    try:
        moment = dt.datetime.strptime(str(hearing.get("hearing_time") or "").strip()[:5], "%H:%M")
        clock = f"{moment.hour % 12 or 12}:{moment.minute:02d}{'am' if moment.hour < 12 else 'pm'}"
    except ValueError:
        pass
    where_name, where_address = cc.hearing_location(ctx, str(hearing.get("hearing_date") or "")[:10])
    gaps = [] if case_ref else ["CASE_REF"]
    if not case_ref:
        subject = subject.replace("{{CASE_REF}} || ", "")
    body = cc.drop_lines(body, gaps)
    if not where_address:
        body = body.replace(", {{COURT_ADDRESS}}", "")
    attendance, promise = _attendance(cc.hearing_mode(ctx, hearing), str(hearing.get("join_url") or "").strip())
    if attendance:
        body = body.replace(_MANDATORY, html.escape(" ".join(x for x in (attendance, promise) if x)) + " " + _MANDATORY)
    long_day = f"{day:%A} {_ordinal(day.day)} {day:%B %Y}" if day else ""
    values = {
        "CLIENT_FIRST_NAME": step_email._first_name(ctx.client_name),
        "CASE_REF": case_ref,
        "CASE_NAME": f"{surnames[0]} -V- {surnames[1]}",
        "HEARING_DATE": f"{day:%d.%m.%Y}" if day else "",
        "HEARING_TIME": clock,
        "HEARING_DATE_BLOCK": f"{_ordinal(day.day)} {day:%B %Y}" if day else "",
        "HEARING_DATE_LONG": long_day,
        "COURT_NAME": cc.court_in_a_sentence(where_name or _court_words(hearing.get("court"))),
        "COURT_ADDRESS": where_address,
    }
    subject = cc.fill(subject, {**values, "HEARING_TIME": clock.replace("am", " AM").replace("pm", " PM")}, escape=False)
    body_values = {**values, "CASE_NAME": " -V- ".join(side.upper() for side in sides)}
    body = cc.fill(body, {k: v for k, v in body_values.items() if "{{" + k + "}}" in body}, escape=True)
    return subject, body


def status(ctx: Context) -> dict[str, Any]:
    made = drafted(ctx)
    gone = sent(ctx)
    if gone:
        when = str(gone[0].get("sentDateTime") or "")[:10] or "an unknown date"
        view = result(
            "done",
            f"The court's papers and hearing date went to the client on {when}.",
            can_run=False,
            links=[{"label": "Open the sent email in Outlook", "url": str(gone[0].get("webLink") or "")}],
        )
        return view if made else {**view, "outside": "found"}
    if made:
        return result(
            "attention",
            "The email to the client is drafted. Review it in Drafts and send it.",
            [
                f"Drafted at {str(made.get('created_utc') or '')[:16].replace('T', ' ')} UTC. It is not drafted again.",
                "Done once it is in the sent folder." if gone is not None else "The sent folder could not be read just now.",
            ],
            can_run=False,
            actor=ACTOR_YOU,
        )
    early, facts = _ready(ctx)
    if early is not None:
        return early
    names = ", ".join(p.rsplit("/", 1)[-1] for p in facts["paths"])
    note = refusal_note(ctx)
    if facts.get("ex_parte"):
        return result(
            "todo",
            "Ready to draft the ex-parte hearing email to the client.",
            [
                f"To: the client, from the firm's own ex-parte template. Hearing: {facts['date']} (from the hearing calendar); no order is on file yet.",
                f"Attaches the court's notice of hearing only: {names}." if facts["paths"] else "Attaches nothing: the court sent no notice of hearing.",
                "Nothing is sent.",
                *([note] if note else []),
            ],
            can_run=True,
            run_label="Draft email to the client",
            actor=ACTOR_FLOW,
        )
    detail = [
        f"To: the client, from the firm's own order-to-client template. Hearing: {facts['date']} (from the hearing calendar).",
        f"Attaches only the notice of hearing and the order: {names}.",
        "Nothing else the court sent goes to the client. Nothing is sent.",
        *([note] if note else []),
    ]
    return result("todo", "Ready to draft the court's notice of hearing and the order to the client.", detail, can_run=True, run_label="Draft email to the client", actor=ACTOR_FLOW)


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    from documents.placeholder_check import PlaceholderInDraft

    if drafted(ctx):
        return {"ok": False, "summary": "The email to the client was drafted once already. Nothing was made."}
    if sent(ctx):
        return {"ok": False, "summary": "The email to the client is already in the sent folder. Nothing was made."}
    early, facts = _ready(ctx)
    if early is not None:
        return {"ok": False, "summary": f"Nothing was drafted: {early['summary']}"}
    names = [p.rsplit("/", 1)[-1] for p in facts["paths"]]
    if facts.get("ex_parte"):
        subject, body = build_ex_parte(ctx, hearing=facts["hearing"])
    else:
        subject, body = build(ctx, hearing=facts["hearing"], paths=facts["paths"])
    files = [(name, cc.download(path)) for name, path in zip(names, facts["paths"])]
    try:
        cc.make_draft(ctx, subject=subject, html_body=body, to=[ctx.email], files=files, source="caseflow-client-papers")
    except PlaceholderInDraft as exc:
        return {"ok": False, "summary": cc.placeholder_refusal(exc)}
    note = refusal_note(ctx)
    return {"ok": True, "summary": f"{note + ' ' if note else ''}Email to the client drafted with {len(files)} court documents (the notice of hearing and the order) and the hearing date {facts['date']}. Find it in Drafts, marked AI DRAFTED. Nothing was sent.{_address_warning(ctx)}"[:600]}
