#!/usr/bin/env python3
"The new-client forms pack: one Documenso envelope, one signing link, one email."
from __future__ import annotations

import argparse
import datetime as dt
import html
import sys
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import firm_profile
from agents import documenso_form_templates as forms
from agents import documenso_form_titles as form_titles
import firm_pack

EMAIL_TEMPLATE = firm_pack.path("templates", "Email Templates", "new-client-pack-to-client.eml")
PREVIEW_LINK = firm_profile.load_profile().site_url("sign") + "/sign/PREVIEW-ONLY"

DOCUMENT_LINES = {
    "new-client": ("New Client Form", "New Client Form – to provide your personal and case details."),
    "loa": ("Letter of Authority", "Letter of Authority – authorising us to act on your behalf where appropriate."),
    "respondent": (
        "Opponent Info Form",
        "Opponent Info Form – to provide the details you hold about the other party. If you do not know the answer to a question, you may leave that field blank.",
    ),
    "legal-aid": ("Legal Aid Info Form", "Legal Aid Info Form – to provide the details we need for your Legal Aid application."),
}
LEGAL_AID_ITEMS = (
    "A screenshot from your Universal Credit online account showing your current award.",
    "Bank statements for the last three months for all accounts held in your name, showing the account details and balances.",
    "Evidence of domestic abuse, such as a supporting letter from a domestic abuse organisation or an existing Non-Molestation Order.",
)

EXTRA_FORM_LINKS: dict[str, str] = {
    "respondent": "Sign your Opponent Info Form",
    "legal-aid": "Sign your Legal Aid Info Form",
}


def _members(pack: str) -> tuple[str, ...]:
    return forms._pack(pack)[1]


def _check_extra_forms(extra_forms: Sequence[str]) -> list[str]:
    keys = list(extra_forms)
    for key in keys:
        if key not in EXTRA_FORM_LINKS:
            raise ValueError(f"Not a form that can go with the pack: {key!r}.")
    if len(set(keys)) != len(keys):
        raise ValueError("Each extra form goes in the email once.")
    return keys


def _listed(pack: str, extra_forms: Sequence[str] = ()) -> tuple[str, ...]:
    "The pack's own forms, then each extra form, in the order the email names them."
    return _members(pack) + tuple(_check_extra_forms(extra_forms))


def _join(names: Sequence[str], last: str) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + last + names[-1]


def subject_documents(pack: str, extra_forms: Sequence[str] = ()) -> str:
    "The email's document names for the subject line, joined with commas and an ampersand."
    return _join([DOCUMENT_LINES[form][0] for form in _listed(pack, extra_forms)], " & ")


def document_list_html(pack: str, extra_forms: Sequence[str] = ()) -> str:
    return "\n".join(
        f"<div>{number}) {html.escape(DOCUMENT_LINES[form][1])}</div>"
        for number, form in enumerate(_listed(pack, extra_forms), start=1)
    )


def extra_document_list_html(pack: str, extra_forms: Sequence[str] = ()) -> str:
    "Items for a client applying for legal aid, numbered on from the email's own documents."
    start = len(_listed(pack, extra_forms)) + 1
    return "\n".join(f"<div>{number}) {html.escape(item)}</div>" for number, item in enumerate(LEGAL_AID_ITEMS, start=start))


def _link(url: str, label: str) -> str:
    "One signing button on its own line."
    from onboarding.pipeline import email_button

    return f"<div>{email_button.button(url, label)}</div>"


def signing_link_paragraph(signing_url: str, label: str = "Sign your documents") -> str:
    return _link(signing_url, label)


def extra_links_html(links: Sequence[tuple[str, str]]) -> str:
    "One button per extra form, each its own envelope, each after a blank line."
    return "".join("<div><br></div>" + _link(url, EXTRA_FORM_LINKS[key]) for key, url in links)


def _pack_names(pack: str) -> str:
    return _join([DOCUMENT_LINES[form][0] for form in _members(pack)], " and ")


def link_note(pack: str, extra_forms: Sequence[str] = ()) -> str:
    "What the email says about the buttons: one for the pack's documents, plus a separate button per extra form."
    which = "both" if len(_members(pack)) == 2 else "all of the"
    if not extra_forms:
        return (
            f"The button provides access to {which} documents. You only need to enter your name and signature once, "
            f"and these will apply to {which} documents."
        )
    extras = _join([DOCUMENT_LINES[key][0] for key in extra_forms], " and ")
    return (
        f"The first button provides access to the {_pack_names(pack)}. You only need to enter your name and signature once, "
        f"and these will apply to {which} documents. "
        f"Please note that the {extras} {'is' if len(extra_forms) == 1 else 'are'} separate from those documents, with "
        f"{'its own button' if len(extra_forms) == 1 else 'their own buttons'}. You may complete and sign each one independently."
    )


def load_email_template() -> tuple[str, str]:
    message = BytesParser(policy=policy.default).parsebytes(EMAIL_TEMPLATE.read_bytes())
    subject = " ".join(str(message.get("Subject") or "").split())
    body = str(message.get_content())
    if not subject or "<html" not in body:
        raise RuntimeError("New client pack email template is missing a subject or HTML body.")
    return subject, body


def build_draft_payload(
    pack: str, *, client_name: str, client_email: str, signing_url: str, extra_links: Sequence[tuple[str, str]] = ()
) -> dict[str, Any]:
    "Draft payload for Graph, identical in wording every time."
    from graph_mail_safe_ops import _prepare_draft_body, _recipient_rows, draft_categories

    name = " ".join(client_name.split())
    if not name or not client_email.strip():
        raise ValueError("A client name and email are both required.")
    extra_forms = _check_extra_forms(key for key, _url in extra_links)
    subject_template, body = load_email_template()
    subject = subject_template.replace("{{SUBJECT_DOCUMENTS}}", subject_documents(pack, extra_forms))
    if extra_forms:
        main_link = signing_link_paragraph(signing_url, f"Sign your {_pack_names(pack)}")
    else:
        main_link = signing_link_paragraph(signing_url)
    for marker, value in (
        ("{{CLIENT_NAME}}", html.escape(name)),
        ("{{CLIENT_EMAIL}}", html.escape(client_email.strip())),
        ("{{LINK_WORDS}}", "buttons" if extra_forms else "button"),
        ("{{LINK_NOTE}}", html.escape(link_note(pack, extra_forms))),
    ):
        body = body.replace(marker, value)
    for marker, block in (
        ("{{DOCUMENT_LIST}}", document_list_html(pack, extra_forms)),
        ("{{SIGNING_LINK_PARAGRAPH}}", main_link + extra_links_html(extra_links)),
        ("{{EXTRA_DOCUMENT_LIST}}", extra_document_list_html(pack, extra_forms)),
    ):
        body = body.replace(marker, block)
    leftover = [token for token in ("{{", "}}") if token in body.replace("{{DATE}}", "")]
    if leftover:
        raise RuntimeError("Unfilled placeholder left in the new client pack email.")
    html_body = body[body.index("<html") :]
    return {
        "subject": subject,
        "body": {"contentType": "HTML", "content": _prepare_draft_body(html_body, "HTML")},
        "toRecipients": _recipient_rows([client_email.strip()]),
        "ccRecipients": [],
        "bccRecipients": [],
        "isDraft": True,
        "categories": draft_categories(),
        "attachments": [],
    }


def create_pack_draft(
    pack: str,
    *,
    client_name: str,
    client_email: str,
    shared: Mapping[str, str] | None = None,
    external_id: str = "",
    mail_client: Any = None,
    recipient_confirmed: bool = False,
    extra_forms: Sequence[str] = (),
    existing: Mapping[str, Any] | None = None,
    on_made: Callable[[str, Any], None] | None = None,
) -> dict[str, Any]:
    "Documenso envelope (prefilled, not emailed by Documenso) plus the Outlook draft."
    from recipient_identity import NEEDS_CONFIRMATION, REFUSE, check_client_recipient
    from clientdb_sql import client_email_owner_lookup

    address_check = check_client_recipient(
        expected_names=[client_name], addresses=[client_email], owner_lookup=client_email_owner_lookup([client_email])
    )
    address_warning = (
        str(address_check.reason or "the address needs a check before it is sent.")
        if address_check.decision in (NEEDS_CONFIRMATION, REFUSE) and not recipient_confirmed
        else ""
    )
    extra_keys = _check_extra_forms(extra_forms)
    external_id = forms.de.require_external_id(external_id)
    known = {str(k): str(v) for k, v in dict(existing or {}).items() if v}
    reused: list[str] = []

    def envelope_link(key: str, make: Callable[[], Mapping[str, Any]]) -> tuple[str, str]:
        if known.get(key):
            reused.append(key)
            return known[key], existing_signing_link(known[key])
        envelope = make()
        envelope_id = str(envelope.get("envelopeId") or "")
        if on_made is not None and envelope_id:
            on_made(key, envelope_id)
        return envelope_id, forms.send(envelope)

    envelope_id, signing_url = envelope_link(
        pack,
        lambda: forms.instantiate_pack(pack, recipient_name=client_name, recipient_email=client_email, shared=shared, external_id=external_id),
    )
    extras: list[tuple[str, str]] = []
    extra_envelopes: dict[str, Any] = {}
    for key in extra_keys:
        extra_id, extra_url = envelope_link(
            key, lambda key=key: forms.instantiate(key, recipient_name=client_name, recipient_email=client_email, external_id=external_id)
        )
        extras.append((key, extra_url))
        extra_envelopes[key] = extra_id
    payload = build_draft_payload(pack, client_name=client_name, client_email=client_email, signing_url=signing_url, extra_links=extras)
    if mail_client is None:
        from agents.onboarding_loa import graph_mail_client_from_env

        mail_client = graph_mail_client_from_env()
    created = existing_draft(mail_client, known["draft"]) if known.get("draft") else None
    if created is None and existing is not None:
        created = find_pack_draft(mail_client, client_email, payload["subject"], signing_url)
    if created is not None:
        reused.append("draft")
    else:
        from graph_mail_safe_ops import post_draft_payload

        created = post_draft_payload(mail_client, payload, matter_id=external_id, client_name=client_name, source="new-client-pack")
        if on_made is not None:
            on_made("draft", created.get("id"))
    return {
        "envelope_id": envelope_id,
        "extra_envelopes": extra_envelopes,
        "draft_id": created.get("id"),
        "web_link": created.get("webLink", ""),
        "subject": payload["subject"],
        "reused": reused,
        "address_warning": address_warning,
    }


REUSABLE_STATUSES = ("DRAFT", "PENDING")


def existing_signing_link(envelope_id: str) -> str:
    "The client's signing link for an envelope an earlier, unfinished press made. One that was"
    from agents import documenso_envelopes as de

    state = de.envelope_signing_state(envelope_id)
    if state["status"] == "DRAFT":
        stored = de.read_envelope(envelope_id, token=de.api_token())
        return forms.send({"envelopeId": envelope_id, "recipients": stored.get("recipients") or []})
    if state["status"] in REUSABLE_STATUSES and state["signing_url"]:
        return state["signing_url"]
    raise de.DocumensoError(
        f"Documenso envelope {envelope_id} from the earlier press is {state['status'] or 'unreadable'}; it cannot be used again."
    )


def existing_draft(mail_client: Any, draft_id: str) -> dict[str, Any] | None:
    "The Outlook draft an earlier, unfinished press made (``{\"id\", \"webLink\"}``), or None when it"
    import urllib.parse

    from graph_mail_safe_ops import GraphError

    try:
        found = mail_client.graph(
            "GET", mail_client.mailbox_path(f"/messages/{urllib.parse.quote(draft_id, safe='')}"), params={"$select": "id,webLink"}
        )
    except GraphError as exc:
        if getattr(exc, "status", 0) == 404:
            return None
        raise
    return {"id": str((found or {}).get("id") or draft_id), "webLink": str((found or {}).get("webLink") or "")}


def find_pack_draft(mail_client: Any, client_email: str, subject: str, signing_url: str) -> dict[str, Any] | None:
    "A draft in Outlook's Drafts made for this very envelope: to the client, with the pack's"
    import urllib.parse

    from graph_mail_safe_ops import search_messages

    from documents.placeholder_check import plain_subject

    address = client_email.strip().lower()
    want = " ".join(subject.lower().split())
    for row in search_messages(mail_client, address, folder="drafts", top=25):
        if not row.get("isDraft") or " ".join(plain_subject(row.get("subject")).lower().split()) != want:
            continue
        to = {str(((r or {}).get("emailAddress") or {}).get("address") or "").strip().lower() for r in row.get("toRecipients") or []}
        if address not in to or not row.get("id"):
            continue
        full = mail_client.graph(
            "GET", mail_client.mailbox_path(f"/messages/{urllib.parse.quote(str(row['id']), safe='')}"), params={"$select": "id,webLink,body"}
        )
        content = str(((full or {}).get("body") or {}).get("content") or "")
        if signing_url and (signing_url in content or html.escape(signing_url, quote=True) in content):
            return {"id": str(row["id"]), "webLink": str((full or {}).get("webLink") or row.get("webLink") or "")}
    return None


_TITLE_KEYS = tuple((prefix, form_titles.PACK_KEY_BY_KIND[kind]) for kind, prefixes in form_titles.TITLES_BY_KIND.items() for prefix in prefixes)


def envelopes_already_made(external_id: str) -> dict[str, str]:
    "Envelopes Documenso already holds for this pending reference (``pending:<id>``), by the key"
    from agents import documenso_envelopes as de

    found: dict[str, str] = {}
    rows = sorted(de.matter_envelopes(external_id), key=lambda r: str(r.get("createdAt") or ""))
    for row in rows:
        if str(row.get("status") or "").upper() not in REUSABLE_STATUSES:
            continue
        title = str(row.get("title") or "").strip().lower()
        key = next((k for prefix, k in _TITLE_KEYS if title.startswith(prefix)), "")
        if key and row.get("id") and key not in found:
            found[key] = str(row["id"])
    return found


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pack", required=True, choices=sorted(forms.PACKS))
    parser.add_argument("--name", required=True)
    parser.add_argument("--email", required=True)
    for key in ("first-name", "surname", "address", "postcode", "dob", "phone", "mobile"):
        parser.add_argument(f"--{key}", default="")
    parser.add_argument(
        "--extra-form", action="append", default=[], choices=sorted(EXTRA_FORM_LINKS),
        help="A form on its own envelope with its own link in the same email (repeatable).",
    )
    parser.add_argument("--preview", type=Path, help="Write the email HTML here and create nothing.")
    parser.add_argument("--create", action="store_true", help="Create the Documenso envelope and the Outlook draft.")
    parser.add_argument(
        "--matter", default="",
        help="The matter number the signed forms file under (needed with --create): the envelope's externalId.",
    )
    parser.add_argument("--address-checked", action="store_true", help="The email address has been checked as the client's, though it does not carry their name: drops the address warning.")
    args = parser.parse_args(argv)
    shared = {
        key: getattr(args, key)
        for key in ("first_name", "surname", "address", "postcode", "dob", "phone", "mobile")
        if getattr(args, key)
    }
    if args.create:
        if not args.matter.strip():
            parser.error("--create needs --matter: a signed pack with no matter number cannot be filed.")
        print(
            create_pack_draft(
                args.pack, client_name=args.name, client_email=args.email, shared=shared, external_id=args.matter.strip(),
                recipient_confirmed=args.address_checked, extra_forms=args.extra_form,
            )
        )
        return 0
    payload = build_draft_payload(
        args.pack, client_name=args.name, client_email=args.email, signing_url=PREVIEW_LINK,
        extra_links=[(key, PREVIEW_LINK) for key in args.extra_form],
    )
    print("Subject:", payload["subject"])
    print("Prefill:", forms.shared_prefill(args.pack, **shared) or "none")
    if args.preview:
        args.preview.write_text(payload["body"]["content"], encoding="utf-8")
        print("Preview written to", args.preview)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
