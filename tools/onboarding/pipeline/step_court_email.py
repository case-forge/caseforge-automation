from __future__ import annotations

import logging
import re
import time
from typing import Any

from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, NOT_NEEDED, Context, _as_utc, events, last_ok_event, london_date, result, step_ref
from onboarding.pipeline import court_common as cc
from onboarding.pipeline import pba_authority
from onboarding.pipeline import portal_courts

STEP = "court_email"
RETIRED_REFERRALPARTNER_UPDATE = "referralpartner_update"
PORTAL_FILED = "portal_filed"
PORTAL_FILED_VARIANT = {"key": PORTAL_FILED, "label": "I have filed it through the portal"}
DRAFT_ANYWAY = "draft_anyway"
DRAFT_ANYWAY_VARIANT = {"key": DRAFT_ANYWAY, "label": "Draft court email anyway"}
_TEMPLATES = {
    (("NMO",), ()): "family-to-court",
    (("NMO", "OO"), ()): "family-and-occupation-to-court",
    ((), ("PSO",)): "children-to-court",
    (("NMO",), ("PSO",)): "children-and-family-to-court",
    ((), ("CAO",)): "child-arrangements-to-court",
    ((), ("SIO",)): "specific-issue-to-court",
    (("NMO",), ("CAO",)): "child-arrangements-and-family-to-court",
    (("NMO",), ("SIO",)): "specific-issue-and-family-to-court",
    (("NMO", "OO"), ("PSO",)): "children-family-and-occupation-to-court",
}
SENT_TTL_SECONDS = 600.0
NOT_SENT_TTL_SECONDS = 60.0
FINDER_TTL_SECONDS = 3600.0
_SENT_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_FINDER_CACHE: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}


def template_for(codes: list[str], has_c8: bool) -> tuple[str, str]:
    family = tuple(c for c in codes if c in cc.FAMILY_ORDERS)
    children = tuple(c for c in codes if c in cc.CHILDREN_ORDERS)
    base = _TEMPLATES.get((family, children))
    if not base:
        orders = ", ".join(codes) or "none recorded"
        return "", f"No court email template fits these orders ({orders}). Draft this one by hand, or add a template for the mix."
    return f"{base}{'-c8' if has_c8 else ''}.eml", ""


def drafted_ever(ctx: Context) -> dict[str, Any] | None:
    return next(
        (e for e in events(ctx.matter_id, limit=1000) if e["step"] == STEP and e["status"] == "ok" and e.get("instance") not in (PORTAL_FILED, RETIRED_REFERRALPARTNER_UPDATE)),
        None,
    )


def interrupted(ctx: Context) -> bool:
    own_skipped = False
    for e in events(ctx.matter_id, limit=1000):
        if e["step"] == "reset":
            return False
        if e["step"] != STEP:
            continue
        if e["status"] == "started":
            if not own_skipped:
                own_skipped = True
                continue
            return True
        if e["status"] in ("ok", "failed"):
            return False
    return False


def portal_filed(ctx: Context) -> dict[str, Any] | None:
    return last_ok_event(ctx.matter_id, STEP, instance=PORTAL_FILED)


def court_confirmed(ctx: Context) -> dict[str, Any] | None:
    try:
        from mail_intake import court_confirmation
        from onboarding.pipeline import milestones

        row = milestones.stored(str(ctx.matter_id)).get("filed") or {}
    except Exception:
        return None
    if row.get("at") and row.get("source") == court_confirmation.SOURCE:
        return {"created_utc": str(row["at"]), "link": str(row.get("link") or "")}
    return None


def gone_to_court(ctx: Context) -> tuple[str, str]:
    sent = _sent(ctx)
    if sent:
        return str(sent.get("sent") or "")[:10], "the court email was sent"
    filed = portal_filed(ctx)
    if filed:
        return str(filed.get("created_utc") or "")[:10], "the application was filed through the court's portal"
    confirmed = court_confirmed(ctx)
    if confirmed:
        return confirmed["created_utc"][:10], "the court service confirmed the application"
    return "", ""


def _recipients(row: dict[str, Any]) -> list[str]:
    out = []
    for field in ("toRecipients", "ccRecipients", "bccRecipients"):
        out += [str(((r or {}).get("emailAddress") or {}).get("address") or "") for r in row.get(field) or []]
    return out


_VERSUS = re.compile(r"\s+-?\s*(?:v|vs|versus)\s*-?\s+", re.IGNORECASE)


def _versus(text: str) -> str:
    return _VERSUS.sub(" v ", " ".join(str(text or "").split())).lower()


def sent_court_email(ctx: Context) -> dict[str, Any] | None:
    from graph_mail_safe_ops import search_messages
    from onboarding.matter_court import is_court_address

    name = cc.case_name(ctx)
    if not name:
        return None
    key = f"{ctx.matter_id}|{name.lower()}"
    hit = _SENT_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < (SENT_TTL_SECONDS if hit[1] else NOT_SENT_TTL_SECONDS):
        return hit[1]
    from documents.placeholder_check import plain_subject

    forms = [_versus(f) for f in cc.case_name_forms(ctx)]
    rows: list[dict[str, Any]] = []
    for form in cc.case_name_forms(ctx):
        rows += list(search_messages(cc.mail_client(), form, folder="sentitems", top=25) or [])
    found = None
    opened = _as_utc(ctx.created_utc)
    for row in rows:
        sent_at = _as_utc(row.get("sentDateTime"))
        if opened and sent_at and sent_at < opened:
            continue
        subject = _versus(plain_subject(row.get("subject")))
        if (
            subject.startswith("without notice")
            and "application for" in subject
            and subject.endswith(tuple(forms))
            and any(is_court_address(a) for a in _recipients(row))
        ):
            found = {
                "subject": str(row.get("subject") or ""), "sent": str(row.get("sentDateTime") or ""), "link": str(row.get("webLink") or ""),
                "to": sorted({a.strip().lower() for a in (str(((r or {}).get("emailAddress") or {}).get("address") or "") for field in ("toRecipients", "ccRecipients", "bccRecipients") for r in row.get(field) or []) if is_court_address(a)}),
            }
            break
    _SENT_CACHE[key] = (time.monotonic(), found)
    return found


def _sent(ctx: Context) -> dict[str, Any] | None:
    try:
        return ctx.cached("court-email-sent", lambda: sent_court_email(ctx))
    except Exception:
        return None


def auto_blocker(ctx: Context) -> str:
    try:
        portal = portal_courts.for_matter_strict(ctx)
    except Exception as exc:
        return f"whether this court takes applications only through the portal could not be checked ({_why(exc)})."
    if portal:
        return f"{portal} {portal_courts.PORTAL_NOTE}."
    try:
        sent_court_email(ctx)
    except Exception as exc:
        return f"the sent folder could not be read ({type(exc).__name__}), so it is not known whether the court email has already gone."
    return ""


def _why(exc: BaseException) -> str:
    return str(exc) if isinstance(exc, portal_courts.PortalCourtsUnreadable) else type(exc).__name__


def finder_courts(ctx: Context) -> list[dict[str, Any]]:
    from onboarding.pipeline import step_statement
    from documents import court_finder as finder

    postcode, area = step_statement.client_postcode(ctx), step_statement.service_area(ctx)
    if not postcode:
        return []
    key = (postcode.upper().replace(" ", ""), area)
    hit = _FINDER_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < FINDER_TTL_SECONDS:
        return hit[1]
    out = finder.find_nearest_courts(postcode, area, detail_limit=finder.TOP_COURT_COUNT)
    rows = list(out.get("nearest_courts") or []) if out.get("ok") else []
    _FINDER_CACHE[key] = (time.monotonic(), rows)
    return rows


def _first_family_email(row: dict[str, Any]) -> str:
    from onboarding.matter_court import is_court_address

    for item in row.get("family_emails") or []:
        value = item.get("value") if isinstance(item, dict) else item
        if is_court_address(str(value or "")):
            return str(value).strip().lower()
    return ""


def record_court_from_header(ctx: Context, header_court: str) -> bool:
    from documents.court_heading import court_line
    from documents.court_of_record import first_family_court, venue_from_finder_name
    from documents.family_court_names import COURT_TO_CONFIRM
    from onboarding import matter_court
    from onboarding.pipeline import step_statement

    court = " ".join(str(header_court or "").split())
    if not court or court == COURT_TO_CONFIRM or "to be confirmed" in court.lower():
        return False
    if matter_court.recorded_court(ctx.matter_id):
        return False
    top = first_family_court(finder_courts(ctx))
    if top is None or not _first_family_email(top):
        return False
    venue = venue_from_finder_name(str(top.get("name") or ""))
    if not venue or court_line(venue).lower() != court_line(court).lower():
        return False
    out = matter_court.record_court_from_finder(
        ctx.matter_id, top, postcode=step_statement.client_postcode(ctx), service_area=step_statement.service_area(ctx)
    )
    return bool(out.get("ok") and out.get("email"))


def statement_header_court(ctx: Context) -> str:
    import io

    from docx import Document
    from documents.court_of_record import extract_court_from_text
    from onboarding.pipeline import step_statement

    name = step_statement.output_name(ctx)
    folder = cc.prelim_path(ctx)
    if name.lower() not in {n.lower() for n in cc.files_in(ctx, folder)}:
        return ""
    doc = Document(io.BytesIO(cc.download(f"{folder}/{name}")))
    return extract_court_from_text("\n".join(p.text for p in doc.paragraphs[:25]))


def auto_confirm_from_statement(ctx: Context) -> bool:
    try:
        from onboarding import matter_court

        if matter_court.recorded_court(ctx.matter_id):
            return False
        return record_court_from_header(ctx, statement_header_court(ctx))
    except Exception as exc:
        logging.getLogger(__name__).warning("court from the statement header not recorded (%s)", type(exc).__name__)
        return False


def _order_codes(ctx: Context) -> list[str] | None:
    try:
        return list(ctx.order_info.codes) or None
    except Exception:
        return None


def court_email(ctx: Context) -> tuple[str | None, str]:
    from onboarding.matter_court import get_matter_court_email

    def read() -> tuple[str | None, str]:
        return get_matter_court_email(ctx.matter_id, mailbox_search=False, sending=True, order_codes=_order_codes(ctx))

    found = ctx.cached("court-email", read)
    if found[0] or not ctx.cached("court-auto-confirm", lambda: auto_confirm_from_statement(ctx)):
        return found
    ctx._cache.pop("court-email", None)
    return ctx.cached("court-email", read)


def confirm(ctx: Context, court: str, email: str = "") -> str:
    from onboarding import matter_court
    from onboarding.pipeline import step_statement

    court = " ".join(str(court or "").split())
    email = matter_court.normalise_email(email)
    if not court and not email:
        raise ValueError("Choose the court, or type its email.")
    said = []
    if court:
        row = next((r for r in finder_courts(ctx) if " ".join(str(r.get("name") or "").split()).lower() == court.lower()), None)
        if row is None:
            raise ValueError("That court is not one of the nearest courts the court finder gives for the client's postcode.")
        out = matter_court.record_court_from_finder(
            ctx.matter_id, row, postcode=step_statement.client_postcode(ctx), service_area=step_statement.service_area(ctx)
        )
        if not out.get("ok"):
            raise ValueError(f"The court was not recorded: {out.get('reason')}")
        said.append(f"{out['court']}" + (f", {out['email']}" if out.get("email") else ""))
    if email:
        stored = matter_court.record_court_email(ctx.matter_id, email, source="caseflow_confirmed")
        said.append(f"court email {stored['email']}")
    return "; ".join(said)


def _attachments(ctx: Context, codes: list[str]) -> tuple[list[str], list[str], bool]:
    paths: list[str] = []
    missing: list[str] = []
    yours = False

    def want(found: str, why: str, *, person: bool = False) -> None:
        nonlocal yours
        if found:
            paths.append(found)
        else:
            missing.append(why)
            yours = yours or person

    for name in cc.final_form_names(ctx, codes):
        want(cc.find_file(ctx, cc.form_paths(ctx), name), f"{name} (printed by a person, {step_ref('court_pack')})", person=True)
    want(cc.signed_ws(ctx), f"the signed {cc.signed_ws_name(ctx)}")
    for name in cc.draft_order_names(ctx, codes):
        want(cc.find_file(ctx, [cc.prelim_path(ctx)], name), f"{name} ({step_ref('court_pack')})")
    want(cc.notice_pdf(ctx), f"the Notice of Acting PDF ({step_ref('court_pack')})")
    if ctx.has_c8:
        c8 = cc.c8_pdfs(ctx)
        if c8:
            paths += c8
        else:
            missing.append("the C8 form PDF (a C8 matter)")
            yours = True
    return paths, missing, yours


def _portal_uploads(ctx: Context) -> list[tuple[str, dict[str, str] | None]]:
    out = []
    for label, path in (
        ("Notice of Acting", cc.notice_pdf(ctx)),
        *((f"Draft {cc.soft_form_names_module.parse_draft_order_name(name)[0]} order", cc.find_file(ctx, [cc.prelim_path(ctx)], name)) for name in cc.draft_order_names(ctx, cc.order_codes(ctx))),
        ("witness statement", cc.signed_ws(ctx)),
    ):
        if path:
            out.append((label, cc.path_link(ctx, path, f"Open the {label}")))
    return out


def _ready(ctx: Context) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    codes = cc.order_codes(ctx)
    template, why = template_for(codes, ctx.has_c8) if codes else ("", "The matter's order is not recorded.")
    if not template:
        return result("attention", why, can_run=False, actor=ACTOR_YOU), {}
    name = cc.case_name(ctx)
    if not name:
        return result("attention", "The respondent is not recorded on the matter, so the subject cannot name the case.", can_run=False, actor=ACTOR_YOU), {}
    paths, missing, yours = _attachments(ctx, codes)
    if missing:
        return result("blocked", "Waiting for: " + "; ".join(missing) + ".", can_run=False, actor=ACTOR_YOU if yours else ACTOR_FLOW), {}
    to, reason = court_email(ctx)
    if not to:
        rows = finder_courts(ctx)
        detail = [reason]
        if rows:
            top = rows[0]
            mail = _first_family_email(top)
            detail.append(f"Suggested by the GOV.UK court finder: {top.get('name')}" + (f", {mail}" if mail else ", no family email given") + ".")
            detail += [f"Also near: {r.get('name')}" for r in rows[1:3]]
        else:
            detail.append("The court finder gave no court for the client's postcode; record the court on the matter.")
        detail.append("Nothing is drafted until a person confirms the court.")
        return result(
            "attention",
            "Confirm the court before the email is drafted.",
            detail,
            can_run=False,
            actor=ACTOR_YOU,
            court_suggestions=[{"name": str(r.get("name") or ""), "email": _first_family_email(r)} for r in rows[:5] if r.get("name")],
        ), {}
    return None, {"template": template, "case_name": name, "paths": paths, "to": to}


def status(ctx: Context) -> dict[str, Any]:
    sent = _sent(ctx)
    drafted = drafted_ever(ctx)
    if sent:
        when = sent["sent"][:10] or "an unknown date"
        view = result(
            "done",
            f"The court email was sent on {when}.",
            [f"In Sent Items: {sent['subject']}"],
            can_run=False,
            links=[{"label": "Open the sent court email in Outlook", "url": str(sent.get("link") or "")}],
        )
        return view if drafted else {**view, "outside": "found"}
    filed = portal_filed(ctx)
    if filed:
        when = str(filed.get("created_utc") or "")[:10] or "an unknown date"
        view = result(
            "done",
            f"Filed through the court's portal, marked by {filed.get('by') or 'a person'} on {when}.",
            ["No court email is drafted for a portal court."],
            can_run=False,
        )
        return view
    confirmed = court_confirmed(ctx)
    if confirmed:
        when = confirmed["created_utc"][:10] or "an unknown date"
        return result(
            "done",
            f"Filed through the court's portal on {when}: the court service's own confirmation says so.",
            ["No court email is drafted for a portal court.", "Nothing to press: marking it filed would bill the filing again."],
            can_run=False,
            links=[{"label": "Open the court service's confirmation", "url": confirmed["link"]}] if confirmed["link"] else [],
        )
    at_court = "" if drafted else cc.court_has_it(ctx)
    if at_court:
        return result(NOT_NEEDED, f"Not needed: {at_court}", ["No court email is drafted."], can_run=False, actor="")
    portal = portal_courts.for_matter(ctx)
    if portal:
        detail = [
            "Case flow drafts no court email for this court and never opens the portal.",
            f"The forms from {step_ref('court_pack')} are there to copy from. Press the button once it is filed.",
        ]
        links = [{"label": "Open court portal", "url": portal_courts.PORTAL_LOGIN_URL}]
        uploads = _portal_uploads(ctx)
        if uploads:
            detail.append("To upload: " + ", ".join(label for label, _ in uploads) + ".")
            links += [link for _, link in uploads if link]
        if drafted:
            detail.append("A court email was drafted earlier: do not send it to this court.")
        detail.append("Use the online portal. Pressing Draft court email anyway drafts the email for a person to review; it is never drafted by itself.")
        alternatives = portal_alternatives(ctx, portal) if not drafted else []
        detail += alternative_lines(alternatives, portal)
        return result(
            "attention",
            f"{portal} {portal_courts.PORTAL_NOTE}. File the application there, then mark it filed.",
            detail,
            can_run=True,
            run_label=PORTAL_FILED_VARIANT["label"],
            variants=[PORTAL_FILED_VARIANT, DRAFT_ANYWAY_VARIANT],
            actor=ACTOR_YOU,
            links=links,
            **({"court_suggestions": [{"name": a["name"], "email": a["email"]} for a in alternatives]} if alternatives else {}),
        )
    if drafted:
        return result(
            "attention",
            "The court email is drafted. Review it in Drafts and send it.",
            [
                f"Drafted at {str(drafted.get('created_utc') or '')[:16].replace('T', ' ')} UTC.",
                "It is never drafted again: the Notice of Acting goes to court once.",
            ],
            can_run=False,
            actor=ACTOR_YOU,
        )
    early, facts = _ready(ctx)
    call_first = portal_courts.call_first_for_matter(ctx)
    lines: list[str] = []
    extra: dict[str, Any] = {}
    if call_first:
        alternatives = call_first_alternatives(ctx, call_first)
        lines = alternative_lines(alternatives, call_first["name"])
        suggestions = [{"name": a["name"], "email": a["email"]} for a in alternatives]
        extra = {"court_suggestions": suggestions} if suggestions else {}
    if early is not None:
        return {**early, "detail": [*early.get("detail", []), *lines], **extra} if (lines or extra) else early
    stale = stale_form_dates(ctx, facts["paths"])
    return result(
        "todo",
        (f"{stale[0]} " if stale else "") + f"Ready to draft the court email to {facts['to']}.",
        [f"Template: {facts['template']}.", f"Attaches {len(facts['paths'])} documents.", "Nothing is sent.", *cc.copies_note(ctx),
         *stale[1:], *lines],
        can_run=True,
        run_label="Draft court email",
        actor=ACTOR_FLOW,
        **extra,
    )


def stale_form_dates(ctx: Context, paths: list[str]) -> list[str]:
    from london_time import london_today
    from onboarding.pipeline import form_dates

    finals = {name.lower() for name in cc.final_form_names(ctx, cc.order_codes(ctx))}
    forms = [p for p in paths if p.rsplit("/", 1)[-1].lower() in finals]
    try:
        return form_dates.stale_dates(forms, london_today(), cc.download)
    except Exception:
        return []



def easier_alternatives(ctx: Context, is_this_court: Any, tier: int = 1) -> list[dict[str, Any]]:
    from documents.court_of_record import EASY_COURT_MARGIN_MILES, court_tier

    try:
        rows = finder_courts(ctx)
    except Exception:
        return []
    name = lambda r: " ".join(str(r.get("name") or "").split())
    miles = lambda r: r.get("distance_miles") if isinstance(r.get("distance_miles"), (int, float)) else None
    anchor = next((miles(r) for r in rows if is_this_court(name(r)) and miles(r) is not None), None)
    if anchor is None:
        return []
    out = []
    for row in rows:
        dist, mail = miles(row), _first_family_email(row)
        if dist is None or not mail or dist > anchor + EASY_COURT_MARGIN_MILES or court_tier(name(row)) >= tier:
            continue
        if not any(str(t).strip().lower() == "family court" for t in row.get("types") or []):
            continue
        ring = portal_courts.call_first_court(name(row))
        out.append({"name": name(row), "email": mail, "miles": float(dist), "hard_miles": float(anchor), **({"phone": ring["phone"]} if ring else {})})
    return sorted(out, key=lambda a: (court_tier(a["name"]), a["miles"]))[:2]


def call_first_alternatives(ctx: Context, call_first: dict[str, Any]) -> list[dict[str, Any]]:
    return easier_alternatives(ctx, lambda n: bool(portal_courts.call_first_court(n)))


def portal_alternatives(ctx: Context, portal: str) -> list[dict[str, Any]]:
    return easier_alternatives(ctx, lambda n: portal_courts.portal_court(n) == portal, 2)


def alternative_lines(alternatives: list[dict[str, Any]], hard_name: str) -> list[str]:
    return [
        f"{a['name']} is {a['miles']:g} miles away ({hard_name} {a['hard_miles']:g}) and "
        + (f"is a call-first court (ring {a['phone']} first), easier than a portal court, then takes the application by email at " if a.get("phone") else "takes the application by email at ")
        + f"{a['email']}: choose it in Confirm court to send there instead. The statement heading, forms and draft order name "
        "the court: change them to match." for a in alternatives
    ]


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    from documents.placeholder_check import PlaceholderInDraft

    if variant == RETIRED_REFERRALPARTNER_UPDATE:
        return {"ok": False, "summary": "Case flow no longer drafts an update to referrer (they have the export board). Nothing was changed."}
    portal = portal_courts.for_matter(ctx)
    if variant == PORTAL_FILED:
        if not portal:
            return {"ok": False, "summary": "This matter's court is not on the portal-only list, so there is nothing to mark filed. Nothing was changed."}
        if str(by or "").strip().lower() in ("", "auto"):
            return {"ok": False, "summary": "Only a named person can say the application was filed through the portal."}
        from onboarding.pipeline import portal_billing

        billing = portal_billing.bill_press(ctx)
        return {
            "ok": True,
            "summary": f"Filed through the portal of {portal}, marked by {by} on {london_date()}. No court email was drafted. {billing}",
            "instance": PORTAL_FILED,
        }
    if variant == DRAFT_ANYWAY and not portal:
        return {"ok": False, "summary": "This matter's court is not on the portal-only list, so there is nothing to draft anyway. Nothing was changed."}
    if variant == DRAFT_ANYWAY and str(by or "").strip().lower() in ("", "auto"):
        return {"ok": False, "summary": "Only a named person can draft the court email for a portal court."}
    if portal and variant != DRAFT_ANYWAY:
        return {"ok": False, "summary": f"Nothing was drafted: {portal} {portal_courts.PORTAL_NOTE}. File it there, then mark it filed, or press Draft the court email anyway."}
    portal_courts.notify(ctx)
    if drafted_ever(ctx):
        return {"ok": False, "summary": "The court email was drafted once already; the Notice of Acting goes to court once. Nothing was made."}
    if interrupted(ctx):
        return {"ok": False, "summary": "An earlier run of this step stopped part-way and may have drafted to the court. Check Drafts in Outlook, then mark the step done or reset it. Nothing was made."}
    if _sent(ctx):
        return {"ok": False, "summary": "The court email is already in Sent Items. Nothing was made."}
    early, facts = _ready(ctx)
    if early is not None:
        return {"ok": False, "summary": f"Nothing was drafted: {early['summary']}"}
    subject, body = cc.load_template(facts["template"])
    subject = cc.fill(subject, {"CASE_NAME": facts["case_name"]}, escape=False)
    account = pba_authority.values(ctx)
    body = cc.drop_lines(body, [k for k in ("OUR_REFERENCE", "PARTIES") if not account[k]])
    body = cc.fill(body, account, escape=True)
    files = [(p.rsplit("/", 1)[-1], cc.download(p)) for p in facts["paths"]]
    refused, unchecked = _wrong_papers(ctx, facts["paths"], [data for _n, data in files])
    if refused:
        return {"ok": False, "summary": "Nothing was drafted: " + "; ".join(refused) + "."}
    try:
        cc.make_draft(ctx, subject=subject, html_body=body, to=[facts["to"]], files=files, source="caseflow-court-email")
    except PlaceholderInDraft as exc:
        return {"ok": False, "summary": cc.placeholder_refusal(exc)}
    check = f" Check by hand that {', '.join(unchecked)} name{'s' if len(unchecked) == 1 else ''} this client: its text could not be read." if unchecked else ""
    return {
        "ok": True,
        "summary": f"Court email drafted to {facts['to']} with {len(files)} attachments. Find it in Drafts, marked AI DRAFTED. Nothing was sent.{check}",
    }


def _wrong_papers(ctx: Context, paths: list[str], datas: list[bytes]) -> tuple[list[str], list[str]]:
    signed = cc.signed_ws(ctx)
    refused: list[str] = []
    unchecked: list[str] = []
    for path, data in zip(paths, datas):
        name = path.rsplit("/", 1)[-1]
        if path == signed or cc.is_c8(name):
            continue
        ours = cc.is_notice(name) or bool(cc.soft_form_names_module.parse_draft_order_name(name))
        why = cc.wrong_matter(ctx, path, data, unreadable=ours)
        if why:
            refused.append(why)
        elif not ours and not cc.paper_text(name, data).strip():
            unchecked.append(name)
    return refused, unchecked
