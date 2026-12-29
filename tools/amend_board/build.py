"Build the amendment board's page for a matter from its saved witness statement, and optionally issue the link."
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable, Sequence

_TOOLS_DIR = str(Path(__file__).resolve().parents[1])
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

import firm_profile

_PROFILE = firm_profile.load_profile()
PAGE_BASE = _PROFILE.site_url("amend") + "/s/"
FAQ_URL = _PROFILE.site_url("amend") + "/faq"
TOB_URL = _PROFILE.site_url("amend") + "/tob"
PP_URL = _PROFILE.site_url("amend") + "/pp"

_NUMBERED_RE = re.compile(r"^\s*(\d{1,3})\.\s*\t?\s*(.*)$", re.S)
_LETTERED_RE = re.compile(r"^\s*\(?([a-zA-Z])[.)]\s*\t?\s*(\S.*)$", re.S)
_TITLE_RE =re.compile(r"\bWITNESS\s+STATEMENT\s+OF\b", re.I)
_LEAD_RE = re.compile(r"^\s*I,\s")
_TRUTH_HEAD_RE = re.compile(r"^\s*STATEMENT\s+OF\s+TRUTH\s*:?\s*$", re.I)
_END_RE = re.compile(r"^\s*(signed|dated|print(ed)?\s+name|signature)\b", re.I)

CLIENT_SLOTS = frozenset({"respondent_part", "relationship", "types", "scars", "therapy", "lead", "tail", "consequence", "section_45"})


class BuildError(ValueError):
    pass


def _caps_line(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 3 and all(c.isupper() for c in letters) and len(text) <= 120


def firm_kind(text: str) -> tuple[str, bool]:
    "``(edit kind, fold)`` for a body paragraph: ``(\"standard\", True|False)`` for the firm's own wording, else"
    from documents import ws_firm_wording as wording

    block_id = wording.identify(text)
    block = wording.BLOCKS.get(block_id) if block_id else None
    if block is None or block.kind in ("heading", "end"):
        return "client", False
    return "standard", not (set(block.slots) & CLIENT_SLOTS)


def _is_heading(text: str) -> bool:
    from documents import ws_firm_wording as wording

    block_id = wording.identify(text)
    block = wording.BLOCKS.get(block_id) if block_id else None
    return (block is not None and block.kind == "heading") or _caps_line(text)


def snapshot_from_docx(
    docx_bytes: bytes,
    *,
    people: Sequence[dict[str, str]] = (),
    names: Iterable[str] = (),
    questions: Sequence[dict[str, Any]] = (),
    address_withheld: bool = False,
    sign_url: str = "",
    loa_url: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    "``(doc, report)``. ``doc`` is the page's statement; ``report`` holds counts only (no client text), for a terminal."
    from docx import Document

    lines = [p.text.strip() for p in Document(io.BytesIO(docx_bytes)).paragraphs]
    lines = [t for t in lines if t]
    title_at = next((i for i, t in enumerate(lines) if _TITLE_RE.search(t)), None)
    if title_at is None:
        raise BuildError("no title line ('... WITNESS STATEMENT OF ...') was found")
    lead_at = next((i for i in range(title_at + 1, len(lines)) if _LEAD_RE.match(lines[i])), None)
    truth_head = next((i for i in range(title_at + 1, len(lines)) if _TRUTH_HEAD_RE.match(lines[i])), None)
    if truth_head is None or truth_head + 1 >= len(lines):
        raise BuildError("no statement of truth was found")
    truth = lines[truth_head + 1]

    paras: list[dict[str, Any]] = []
    report = {"numbered": 0, "lettered": 0, "headings": 0, "standard": 0, "folded": 0, "unnumbered_locked": 0, "numbers_out_of_order": []}
    if lead_at is not None:
        paras.append({"n": 0, "lead": True, "text": lines[lead_at]})
    start = (lead_at if lead_at is not None else title_at) + 1
    expected = 1
    for text in lines[start:truth_head]:
        if _END_RE.match(text):
            continue
        found = _NUMBERED_RE.match(text)
        if found:
            n, body = int(found.group(1)), found.group(2).strip()
            if n != expected:
                report["numbers_out_of_order"].append(n)
            expected = n + 1
            kind, fold = firm_kind(body)
            item: dict[str, Any] = {"n": n, "text": body}
            if kind == "standard":
                item["edit"] = "standard"
                report["standard"] += 1
                if fold:
                    item["fixed"] = True
                    report["folded"] += 1
            paras.append(item)
            report["numbered"] += 1
        elif (letter := _LETTERED_RE.match(text)) and expected > 1:
            label = letter.group(1).lower()
            paras.append({"kind": "sub", "n": f"{expected - 1}({label})", "label": f"{label}.", "text": letter.group(2).strip()})
            report["lettered"] += 1
        elif _is_heading(text):
            paras.append({"kind": "heading", "text": text})
            report["headings"] += 1
        else:
            paras.append({"kind": "sub", "label": "", "text": text, "edit": "locked"})
            report["unnumbered_locked"] += 1
    if not report["numbered"]:
        raise BuildError("no numbered paragraphs were found")

    known = {p["n"] for p in paras if isinstance(p.get("n"), int) and not p.get("lead")}
    doc: dict[str, Any] = {
        "title": lines[title_at],
        "truth": truth,
        "addressWithheld": bool(address_withheld),
        "names": sorted({n.strip() for n in names if n and n.strip()}),
        "occupations": [],
        "questions": [{"para": int(q["para"]), "text": str(q["text"])} for q in questions if int(q.get("para", -1)) in known and str(q.get("text") or "").strip()],
        "paras": paras,
        "people": [dict(p) for p in people],
        "facts": [],
    }
    for key, url in (("sign_url", sign_url), ("loa_url", loa_url)):
        if url:
            if not url.startswith("https://"):
                raise BuildError(f"{key} is not an https link")
            doc[key] = url
    report["questions"] = len(doc["questions"])
    report["sign_url"] = bool(doc.get("sign_url"))
    report["loa_url"] = bool(doc.get("loa_url"))
    return doc, report


def dob_words(iso: Any) -> str:
    "``2011-08-01`` as ``01.08.2011``, the way the statements write a date of birth; \"\" for anything else."
    found = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", str(iso or "").strip()[:10])
    if not found:
        return ""
    year, month, day = found.groups()
    return f"{day}.{month}.{year}" if 1 <= int(month) <= 12 and 1 <= int(day) <= 31 else ""


def _date_value(value: Any) -> str:
    "A record date shown the way a client reads it (``04.05.2012``); a year or any other text is kept as it is."
    return dob_words(value) or str(value or "").strip()


def people_from_record(client: str, role: str, respondent: str, children: Sequence[str], dobs: dict[str, Any] | None = None) -> list[dict[str, str]]:
    "The details table: names from the record and dates of birth where the record has one (``dobs``: ``client``,"
    dobs = dobs or {}
    kids = list(dobs.get("children") or [])
    out = [{"key": "a", "role": "You", "name": client, "dob": dob_words(dobs.get("client")), "who": role or "Applicant"}]
    if respondent:
        out.append({"key": "r", "role": "Respondent", "name": respondent, "dob": dob_words(dobs.get("respondent"))})
    for i, child in enumerate(children, 1):
        out.append({"key": f"c{i}", "role": f"Child {i}", "name": child, "dob": dob_words(kids[i - 1]) if i - 1 < len(kids) else ""})
    return out


_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_WHEN = rf"(?:(?:\d{{1,2}}(?:st|nd|rd|th)?\s+)?(?:{_MONTHS})\s+)?(?:19|20)\d{{2}}"
_NOT_MARRIED_RE = re.compile(r"\b(?:never\s+married|not\s+married|were\s+not\s+married|unmarried)\b", re.I)


def _sentences(texts: Iterable[str]) -> list[str]:
    return [s.strip() for text in texts for s in re.split(r"(?<=[.!?])\s+", text or "") if s.strip()]


def facts_from(record: dict[str, Any], texts: Iterable[str]) -> list[dict[str, str]]:
    "The six facts the page asks the client to check. Always all six, blank where nothing is known: the server only accepts"
    sentences = _sentences(texts)
    values = {"rel_start": "", "rel_end": "", "mar_start": "", "mar_end": "", "latest": "", "r_addr": ""}
    values["rel_start"] = _date_value(record.get("relationship_start"))
    values["rel_end"] = _date_value(record.get("relationship_end"))
    for s in sentences:
        if re.search(r"\brelationship\b", s, re.I):
            if not values["rel_start"]:
                found = re.search(rf"\b(?:began|started|commenced)\b.*?({_WHEN})", s, re.I)
                values["rel_start"] = found.group(1) if found else ""
            if not values["rel_end"]:
                found = re.search(rf"\b(?:ended|finished|ceased|over)\b.*?({_WHEN})", s, re.I)
                values["rel_end"] = found.group(1) if found else ""
    if record.get("married") is True and record.get("marriage_date"):
        values["mar_start"] = _date_value(record["marriage_date"])
    elif record.get("married") is False or any(_NOT_MARRIED_RE.search(s) for s in sentences):
        values["mar_start"], values["mar_end"] = "Not married", "Not applicable"
    else:
        for s in sentences:
            found = re.search(rf"\bmarried\b.*?({_WHEN})", s, re.I)
            if found and not _NOT_MARRIED_RE.search(s):
                values["mar_start"] = found.group(1)
                break
    values["r_addr"] = str(record.get("respondent_address") or "").strip()
    labels = {"rel_start": "Relationship began", "rel_end": "Relationship ended", "mar_start": "Married on", "mar_end": "Marriage ended",
              "latest": "Date of latest incident", "r_addr": "Resp's address"}
    return [{"key": key, "label": labels[key], "value": values[key]} for key in labels]


def record_details(matter_id: str) -> dict[str, Any]:
    "What the record holds for the details table: dates of birth (client, respondent, children in the order of the names),"
    from clientdb_sql import get_connection

    out: dict[str, Any] = {"children": []}
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT m.relationship_start, m.relationship_end, m.married, m.marriage_date, p.dob_iso FROM matters m "
            "LEFT JOIN people p ON p.person_id = m.primary_person_id WHERE m.matter_id = ?", (matter_id,),
        )
        row = cur.fetchone()
        if row:
            keys = ("relationship_start", "relationship_end", "married", "marriage_date", "client")
            out.update({k: v for k, v in zip(keys, row) if v is not None and str(v).strip() != ""})
        cur.execute("SELECT role, dob_iso, address_text FROM matter_parties WHERE matter_id = ? ORDER BY matter_party_id", (matter_id,))
        for role, dob, address in cur.fetchall():
            if str(role or "").strip().lower() in {"respondent", "respondant", "other party"} and "respondent" not in out:
                out["respondent"] = dob or ""
                out["respondent_address"] = " ".join(str(address or "").split())
        cur.execute(
            "SELECT dob_iso FROM matter_children WHERE matter_id = ? AND LOWER(COALESCE(child_name, '')) NOT LIKE 'unnamed child%' ORDER BY child_id", (matter_id,),
        )
        out["children"] = [r[0] or "" for r in cur.fetchall()]
    return out




def _ws_sign_url(ctx: Any) -> tuple[str, str]:
    "``(link, why not)``: the statement envelope already sent, while it waits for the client. Nothing is made."
    from agents import documenso_envelopes as denv
    from onboarding.pipeline import events, ws_signing

    rows = denv.matter_envelope_records(ctx.matter_id, ws_signing.DRAFT_DOCUMENT_TYPE, strict=True)
    newest = rows[-1] if rows else {}
    number = str(newest.get("envelope_id") or newest.get("document_id") or "").strip()
    if not number:
        words = re.compile(re.escape(ws_signing.DRAFT_ENVELOPE_WORDS) + r"([A-Za-z0-9_\-]{4,})")
        for e in events(ctx.matter_id, limit=1000):
            found = words.search(str(e.get("summary") or "")) if e.get("status") == "ok" else None
            if found:
                number = found.group(1)
                break
    if not number:
        return "", "no statement envelope is on record"
    state = denv.envelope_signing_state(number)
    status, link = str(state.get("status") or ""), str(state.get("signing_url") or "")
    if status == "COMPLETED":
        raise BuildError("the client has already signed the statement: there is nothing to amend")
    if status == "PENDING" and link.startswith("https://"):
        return link, ""
    return "", f"the statement envelope is {status or 'in no known state'} with no signing link"


def _loa_url(ctx: Any) -> tuple[str, str]:
    from onboarding.pipeline import ws_signing

    state, link = ws_signing.loa_state(ctx)
    if state == ws_signing.LOA_PENDING:
        return link, ""
    if state == ws_signing.LOA_COMPLETED:
        return "", "the letter of authority is already signed"
    return "", "the letter of authority's envelope could not be read"


def build_for_matter(matter_id: str, *, round_no: int | None = None) -> tuple[dict[str, Any], dict[str, Any], bytes]:
    "``(doc, report, statement bytes)`` for a matter, from production's record, OneDrive and Documenso. ``round_no`` is the page's round"
    from onboarding import notice_of_acting as noa
    from onboarding import pipeline as pl
    from onboarding.pipeline import step_amend, ws_signing

    ctx = pl.load_context(str(matter_id))
    data = step_amend._download_ws(ctx)
    details = noa.fetch_matter_details(ctx.matter_id)
    role = noa.client_party_role(details)[0] if details else "Applicant"
    children = [str(c) for c in details.get("child_names") or []]
    sign_url, sign_why = _ws_sign_url(ctx)
    loa_url, loa_why = _loa_url(ctx)
    record = record_details(ctx.matter_id)
    people = people_from_record(ctx.client_name, role, ctx.respondent, children, record)
    doc, report = snapshot_from_docx(
        data, people=people, names=[ctx.client_name, ctx.respondent, *children], address_withheld=ctx.has_c8, sign_url=sign_url, loa_url=loa_url,
    )
    doc["facts"] = facts_from(record, [p["text"] for p in doc["paras"] if isinstance(p.get("n"), int) and not p.get("lead")])
    report["dobs_filled"] = sum(1 for p in doc["people"] if p.get("dob"))
    report["people"] = len(doc["people"])
    report["facts_filled"] = sum(1 for f in doc["facts"] if f["value"])
    report["sign_url_missing"] = sign_why
    report["loa_url_missing"] = loa_why
    stamp_doc(doc, round_no=round_no, loa_signed=ws_signing.loa_state(ctx)[0] == ws_signing.LOA_COMPLETED)
    return doc, report, data


def stamp_doc(doc: dict[str, Any], *, round_no: int | None, loa_signed: bool) -> None:
    "What the page says about where the client is: which round it is (the first page is Round 1; the page after the first amendment is"
    doc["round"] = int(round_no or 1)
    if loa_signed:
        doc["loa_signed"] = True


def link_ends_words(expires_at: str) -> str:
    "``Wednesday 3 December 2026 at 1:15am`` in London time, from the store's ``...Z`` time."
    import datetime as dt
    from zoneinfo import ZoneInfo

    when = dt.datetime.fromisoformat(expires_at.replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/London"))
    clock = when.strftime("%I:%M%p").lstrip("0").lower()
    return f"{when.strftime('%A')} {when.day} {when.strftime('%B %Y')} at {clock}"


def life_words(days: int) -> str:
    return "1 day" if days == 1 else f"{days} days"


def amend_fill(page_url: str, expires_at: str, ttl_days: int, *, loa_pending: bool = True, amend_only: bool = False, sign_url: str = "", loa_url: str = "") -> dict[str, str]:
    "The new template's own markers, as HTML. ``loa_pending`` only matters to the amended email (a sentence about the Letter of Authority)."
    import html

    from onboarding.pipeline import email_button, step_email

    if not page_url.startswith(PAGE_BASE):
        raise BuildError("the page link is not on the amendment board's address")
    return {
        "{{AMEND_LINK_BUTTON}}": email_button.button(page_url, step_email.AMEND_ONLY_BUTTON_LABEL, "blue") if amend_only else email_button.button(page_url, step_email.AMEND_PAGE_BUTTON_LABEL, "red"),
        "{{FAQ_BUTTON}}": email_button.outline_button(FAQ_URL, step_email.FAQ_BUTTON_LABEL),
        "{{PROGRESS}}": email_button.progress(1, progress_url(1)),
        "{{LINK_ENDS}}": html.escape(link_ends_words(expires_at)),
        "{{LINK_LIFE}}": html.escape(life_words(ttl_days)),
        "{{APPROVE_BUTTON}}": email_button.button(sign_url, step_email.APPROVE_BUTTON_LABEL, "green") if sign_url else "",
        "{{LOA_BLOCK}}": (
            "<div><b>Your Letter of Authority</b><br>This authorises us to act on your behalf. Please sign it with the button below.</div><div><br></div>"
            f"<div>{email_button.button(loa_url, step_email.LOA_BUTTON_LABEL)}</div><div><br></div>"
            if loa_url and loa_pending else ""
        ),
        "{{TOB_PP_LINE}}": f'<div>Please also read our <a href="{TOB_URL}">Terms of Business</a> and <a href="{PP_URL}">Privacy Notice</a>.</div>',
    }


PICTURE_HOST = _PROFILE.site_url("pictures") + "/"


def progress_url(step: int = 1) -> str:
    "The public address of the progress picture for ``step``: one line in ``context/brand/amend-progress-N-url.txt``, the"
    path = Path(__file__).resolve().parents[2] / "context" / "brand" / f"amend-progress-{int(step)}-url.txt"
    try:
        url = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise BuildError(f"the progress picture address {path.name} is missing") from exc
    if not url.startswith(PICTURE_HOST) or len(url) <= len(PICTURE_HOST) + 8:
        raise BuildError(f"{path.name} is not an address on {PICTURE_HOST} with a secret path")
    return url


def pick_stale(rows: Sequence[dict[str, Any]], recipient: str, subject: str, keep_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    "``(to delete, to leave)``: this client's earlier amendment-page drafts with this subject and a link of this board, once a"
    from graph_mail_safe_ops import stale_ai_drafts

    return stale_ai_drafts(list(rows), recipient=recipient, subjects=[subject], keep_id=keep_id, body_has=PAGE_BASE)


def retire_stale_drafts(mail: Any, recipient: str, subject: str, keep_id: str) -> dict[str, Any]:
    "Delete this client's earlier amendment-page drafts, whose link the new one has just closed, so a stale one cannot be"
    deleted = failed = 0
    try:
        rows = mail.graph(
            "GET", mail.mailbox_path("/mailFolders/drafts/messages"),
            params={"$top": "50", "$orderby": "createdDateTime desc", "$select": "id,subject,categories,createdDateTime,lastModifiedDateTime,toRecipients,isDraft,body"},
        ).get("value", [])
        delete, leave = pick_stale(rows, recipient, subject, keep_id)
    except Exception:
        return {"stale_drafts_deleted": 0, "stale_drafts_left_for_a_person": 0, "stale_lookup_failed": True}
    for row in delete:
        try:
            mail.graph("DELETE", mail.mailbox_path(f"/messages('{row['id']}')"))
            deleted += 1
        except Exception:
            failed += 1
    user, _, domain = recipient.partition("@")
    return {"stale_drafts_deleted": deleted, "stale_delete_failed": failed, "stale_drafts_left_for_a_person": len(leave), "stale_for": f"{user[:1]}***@{domain}"}


def last_round_changes(matter_id: str, *, db_path: Any = None) -> list[dict[str, Any]]:
    "What the client changed in their latest submission, for the page to show on the next round: paragraph number, wording before and"
    from amend_board import links

    conn = links.open_store(db_path)
    try:
        row = conn.execute(
            "SELECT s.payload_json FROM submissions s JOIN links l USING (token_hash) WHERE l.matter_id = ? ORDER BY s.submitted_at DESC, s.rowid DESC LIMIT 1", (str(matter_id),)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return []
    out = []
    for c in json.loads(row[0]).get("paragraphs") or []:
        if isinstance(c, dict) and isinstance(c.get("para"), int) and isinstance(c.get("before"), str):
            out.append({"n": c["para"], "before": c["before"], "after": c["after"] if isinstance(c.get("after"), str) else None})
    return out


def draft_email(matter_id: str, *, ttl_days: int | None = None, arm_when_fits: bool = False, round_no: int | None = None, amended: bool = False, amend_only: bool = False, reuse_page: bool = False) -> dict[str, Any]:
    "Publish the round on the client's page and, when the page is new, make the client's email with its address as an AI DRAFTED draft (a page that already has its address gets the round and no email). Never armed here: with ``arm_when_fits`` (Case"
    import graph_files
    from agents.onboarding_loa import graph_mail_client_from_env
    from graph_mail_safe_ops import post_draft_payload
    from onboarding import pipeline as pl
    from onboarding.pipeline import step_email, step_statement, ws_signing

    from amend_board import links

    doc, report, data = build_for_matter(matter_id, round_no=round_no)
    if amend_only:
        doc["amend_only"] = True
        if not doc.get("loa_signed"):
            raise BuildError("an amend-only link is for a client whose letter of authority is signed")
    if not doc.get("loa_url") and not ((amended or amend_only or reuse_page) and doc.get("loa_signed")):
        raise BuildError(f"no letter of authority link: {report['loa_url_missing']}. This email asks the client to sign it.")
    if not doc.get("sign_url") and not amend_only:
        raise BuildError(f"no statement signing link: {report['sign_url_missing']}")
    ctx = pl.load_context(str(matter_id))
    if not ctx.email:
        raise BuildError("the client has no email address on record")
    days = ttl_days or links.DEFAULT_TTL_DAYS
    last = last_round_changes(matter_id) if (round_no or 0) > 1 else []
    if last:
        doc["last_changes"] = last
    issued = links.publish_round(matter_id, "ws-" + hashlib.sha256(data).hexdigest()[:16], doc, ttl_days=days, new_page=True)
    if not issued["token"]:
        report.update({"drafted": False, "published": True, "link_ends": issued["expires_at"], "armed": False, "gate_fit": False, "draft_id": ""})
        return report
    token = graph_files.token()
    attachments: list[dict[str, str]] = []
    if not amend_only:
        attach_docx, ws_pdf = ws_signing.signing_copies(ctx, token, data)
        stem = step_statement.output_name(ctx).rsplit(".", 1)[0]
        attachments = [step_email._attachment(f"{stem}.docx", attach_docx), step_email._attachment(f"{stem}.pdf", ws_pdf)]
    page_url = PAGE_BASE + issued["token"]
    payload = step_email.build_payload(
        step_email.AUTO_VARIANT, client_name=ctx.client_name, client_email=ctx.email, order_text=ctx.order_text,
        signing_url=doc.get("loa_url") or page_url, ws_signing_url=doc.get("sign_url", ""), attachments=attachments,
        template=step_email.AMEND_ONLY_PAGE_TEMPLATE if amend_only else step_email.AMENDED_PAGE_TEMPLATE if amended else step_email.AMEND_PAGE_TEMPLATE,
        fill=amend_fill(page_url, issued["expires_at"], days, loa_pending=bool(doc.get("loa_url")) and not doc.get("loa_signed"), amend_only=amend_only,
                        sign_url=doc.get("sign_url", ""), loa_url=doc.get("loa_url", "") if not doc.get("loa_signed") else ""),
    )
    gate_fit = False
    if arm_when_fits:
        from onboarding.pipeline import sent_watch

        gate_fit = sent_watch.statement_to_client_ok(
            payload["subject"], [ctx.email], [a["name"] for a in attachments], payload["body"]["content"], page_url
        )
    mail = graph_mail_client_from_env()
    created = post_draft_payload(mail, payload, matter_id=ctx.matter_id, client_name=ctx.client_name, source="amend-page-draft", auto_send=gate_fit)
    new_id = str(created.get("id") or "") if isinstance(created, dict) else ""
    report.update({
        "drafted": bool(new_id), "subject": payload["subject"], "link_ends": issued["expires_at"], "armed": False, "gate_fit": gate_fit,
        "draft_id": new_id, "message_id": str((created or {}).get("internetMessageId") or "") if isinstance(created, dict) else "",
        "web_link": str((created or {}).get("webLink") or "") if isinstance(created, dict) else "",
    })
    if new_id:
        report.update(retire_stale_drafts(mail, ctx.email, payload["subject"], new_id))
    return report


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--matter-id", required=True)
    ap.add_argument("--issue", action="store_true", help="issue the link (ends the matter's earlier live links) and print its URL once")
    ap.add_argument("--draft-email", action="store_true", help="issue the link and make the client's first email as an AI DRAFTED draft (never armed)")
    ap.add_argument("--ttl-days", type=int, default=None)
    ap.add_argument("--amend-only", action="store_true", help="with --draft-email: a new link that only changes the statement (no Sign or Letter of Authority boxes)")
    args = ap.parse_args(argv)
    if args.draft_email:
        try:
            print(json.dumps(draft_email(args.matter_id, ttl_days=args.ttl_days, amend_only=args.amend_only), indent=1))
        except BuildError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
        return 0
    try:
        doc, report, data = build_for_matter(args.matter_id)
    except BuildError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=1))
    if not args.issue:
        return 0
    from amend_board import links

    kwargs = {"ttl_days": args.ttl_days} if args.ttl_days else {}
    issued = links.publish_round(args.matter_id, "ws-" + hashlib.sha256(data).hexdigest()[:16], doc, **kwargs)
    print(f"link ends {issued['expires_at']}")
    print(PAGE_BASE + issued["token"] if issued["token"] else "the client's page already has its address: the new round is on it")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
