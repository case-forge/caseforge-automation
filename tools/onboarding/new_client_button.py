#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import folder_map
from onboarding import new_client_categories as cats

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_CHARS_RE = re.compile(r"^[+(]?[0-9][0-9 ()\-.]*$")


class NewClientError(ValueError):

    def __init__(self, message: str, *, needs_address_check: bool = False):
        super().__init__(message)
        self.needs_address_check = needs_address_check


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def clean_phone(value: Any) -> str:
    import field_shapes

    text = _clean(value)
    if not text:
        return ""
    message = "That telephone number does not look like a UK number. Leave it blank or check it."
    if not _PHONE_CHARS_RE.match(text):
        raise NewClientError(message)
    digits = re.sub(r"\D", "", text.replace("(0)", ""))
    if digits.startswith("0044"):
        digits = "0" + digits[4:]
    elif text.startswith("+"):
        if not digits.startswith("44"):
            raise NewClientError(message)
        digits = "0" + digits[2:]
    if not re.fullmatch(r"0\d{9,10}", digits) or len(set(digits)) < 3 or digits[1] == "0":
        raise NewClientError(message)
    if not field_shapes.looks_like_uk_phone(digits):
        raise NewClientError(message)
    return text


def _intake_module() -> Any:
    path = REPO_ROOT / "tools" / "onboarding" / "referralpartner-intake-check.py"
    spec = importlib.util.spec_from_file_location("referralpartner_intake_check_for_new_client", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def validate(first_name: str, last_name: str, email: str, category: str) -> tuple[str, str, str, cats.Category]:
    first, last, address = _clean(first_name), _clean(last_name), _clean(email).lower()
    if not first or not last:
        raise NewClientError("Enter the client's first name and last name.")
    if not _EMAIL_RE.match(address):
        raise NewClientError("Enter the client's email address.")
    chosen = cats.BY_KEY.get(_clean(category))
    if chosen is None:
        raise NewClientError("Choose a matter.")
    return first, last, address, chosen


def _already_on_file(full_name: str, email: str) -> list[str]:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT person_id FROM dbo.people WHERE canonical_name_key = ? OR LOWER(canonical_name) = LOWER(?) "
            "OR LOWER(email_primary) = LOWER(?)",
            _intake_module()._normalise_name(full_name),
            full_name,
            email or None,
        )
        return [str(row[0]) for row in cur.fetchall()]


def _already_waiting(full_name: str, email: str) -> list[int]:
    from onboarding import pending_new_clients as pending

    return pending.open_for(full_name, email)


MANUAL_SOURCE = "Added manually"


DETAIL_KEYS = (
    "name_first", "name_last", "name_middle", "dob_iso", "nino_canonical",
    "address_line1", "address_line2", "address_line3", "address_line4", "address_postcode", "matter_details",
)


def clean_manual_details(
    *,
    middle_name: str = "",
    dob: str = "",
    nino: str = "",
    address_line1: str = "",
    address_line2: str = "",
    address_line3: str = "",
    address_line4: str = "",
    postcode: str = "",
    matter_details: str = "",
) -> dict[str, str]:
    import field_shapes

    out: dict[str, str] = {}
    middle = _clean(middle_name)
    if middle:
        if len(middle) > 80:
            raise NewClientError("The middle name is too long.")
        out["name_middle"] = middle
    raw_dob = _clean(dob)
    if raw_dob:
        iso = field_shapes.parse_dob(raw_dob)
        if not iso:
            raise NewClientError("That date of birth could not be read. Write it day first, like 20/09/1959, or leave it blank.")
        out["dob_iso"] = iso
    raw_nino = re.sub(r"\s+", "", str(nino or "")).upper()
    if raw_nino:
        if not field_shapes.looks_like_nino(raw_nino):
            raise NewClientError("That NI number does not look right (two letters, six digits, a letter). Leave it blank or check it.")
        out["nino_canonical"] = raw_nino
    lines = [_clean(v) for v in (address_line1, address_line2, address_line3, address_line4)]
    if any(len(v) > 120 for v in lines):
        raise NewClientError("An address line is too long.")
    for number, value in enumerate(lines, start=1):
        if value:
            out[f"address_line{number}"] = value
    raw_post = _clean(postcode)
    if raw_post:
        check = field_shapes.check_uk_postcode(raw_post)
        if check.status == field_shapes.POSTCODE_REPAIRED:
            raise NewClientError(f"{check.reason} Type the postcode you mean, or leave it blank.")
        if check.status != field_shapes.POSTCODE_OK:
            raise NewClientError(f"{check.reason or 'That postcode does not look right.'} Leave it blank or check it.")
        out["address_postcode"] = check.postcode
    if any(k.startswith("address_") for k in out) and "address_line1" not in out:
        raise NewClientError("Enter the first line of the address, or clear the rest of it.")
    notes = " ".join(str(matter_details or "").split())
    if notes:
        if len(notes) > 1000:
            raise NewClientError("The matter details are too long (1,000 characters at most).")
        out["matter_details"] = notes
    return out


def address_text_of(details: Mapping[str, str]) -> str:
    parts = [details.get(f"address_line{n}", "") for n in range(1, 5)] + [details.get("address_postcode", "")]
    return ", ".join(p for p in parts if p)


def record_fields(
    full_name: str,
    email: str,
    category: cats.Category,
    folder_path: str,
    phone: str = "",
    *,
    source: str = "New client button",
    details: Mapping[str, str] | None = None,
    provenance: str = "",
) -> dict[str, dict[str, Any]]:
    given = {k: v for k, v in (details or {}).items() if k in DETAIL_KEYS and v}
    note = f"Added manually, matter details: {given['matter_details']}" if given.get("matter_details") else ""
    people_extra = {k: v for k, v in given.items() if k != "matter_details"}
    if any(k.startswith("address_") for k in people_extra):
        people_extra["address_text"] = address_text_of(people_extra)
    return {
        "people": {
            "canonical_name": full_name,
            **({"email_primary": email} if email else {}),
            **({"phone_primary": phone} if phone else {}),
            **people_extra,
        },
        "matters": {
            "canonical_name": full_name,
            "client_role": "Applicant",
            "intake_source": source,
            "referral_source": source,
            "order_requested_text": category.label,
            "live_matter_folder": folder_path,
            **({"tracker_notes": note} if note else {}),
        },
        "matter_parties": {
            "role": "Applicant",
            "display_name": full_name,
            **({"email": email} if email else {}),
            **({"dob": given["dob_iso"]} if given.get("dob_iso") else {}),
            **({"address": people_extra["address_text"]} if people_extra.get("address_text") else {}),
            **({"phone": phone} if phone and details is not None else {}),
        },
    }


def create_records(
    full_name: str,
    email: str,
    category: cats.Category,
    folder_path: str,
    phone: str = "",
    *,
    source: str = "New client button",
    details: Mapping[str, str] | None = None,
    provenance: str = "",
) -> dict[str, Any]:
    import hashlib

    import clientdb_sql

    phone = clean_phone(phone)
    fields = record_fields(full_name, email, category, folder_path, phone, source=source, details=details, provenance=provenance)
    person, matter, party = fields["people"], fields["matters"], fields["matter_parties"]
    extra_cols = [c for c in ("name_first", "name_middle", "name_last", "dob_iso", "nino_canonical", "address_text",
                              "address_line1", "address_line2", "address_line3", "address_line4", "address_postcode") if person.get(c)]
    intake = _intake_module()
    now = intake._utc_now_iso()
    name_key = intake._normalise_name(full_name)
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            INSERT INTO dbo.people (
                canonical_name, canonical_name_key, email_primary, phone_primary, phone_digits, created_utc, updated_utc
                {"".join(", " + c for c in extra_cols)}
            )
            OUTPUT INSERTED.person_id
            VALUES (?, ?, ?, ?, ?, ?, ?{", ?" * len(extra_cols)})
            """,
            person["canonical_name"], name_key, person.get("email_primary"),
            phone or None, intake._phone_digits(phone) or None, now, now,
            *[person[c] for c in extra_cols],
        )
        person_id = int(cur.fetchone()[0])
        matter_key = hashlib.sha256(f"newclient|{name_key}|{email}|{now}".encode()).hexdigest()
        cur.execute(
            """
            INSERT INTO dbo.matters (
                matter_key, primary_person_id, canonical_name, client_role,
                intake_source, referral_source, review_required, has_c8,
                order_requested_text, live_matter_folder,
                legal_aid_tracker_status, partner_status, tracker_notes,
                created_utc, updated_utc
            )
            OUTPUT INSERTED.matter_id
            VALUES (?, ?, ?, ?, ?, ?, 0, 0,
                    ?, ?, 'unknown', 'unknown', ?, ?, ?)
            """,
            matter_key, person_id, matter["canonical_name"], matter["client_role"],
            matter["intake_source"], matter["referral_source"],
            matter["order_requested_text"], matter["live_matter_folder"],
            matter.get("tracker_notes"), now, now,
        )
        matter_id = int(cur.fetchone()[0])
        intake._sql_insert_matter_party(
            cur, matter_id, role=party["role"], display_name=party["display_name"], email=party.get("email", ""),
            **{k: party[k] for k in ("dob", "address", "phone") if party.get(k)},
        )
        conn.commit()
    return {"person_id": person_id, "matter_id": matter_id}


_FORM_NAMES = {"respondent": "Opponent Info Form", "legal-aid": "Legal Aid Info Form"}


def _documents(extra_forms: tuple[str, ...]) -> str:
    return " + ".join(["New Client Form + Letter of Authority", *(_FORM_NAMES[k] for k in extra_forms)])


def _pending_plan(first: str, last: str, email: str, category: cats.Category, folder_path: str, extra_forms: tuple[str, ...]) -> dict[str, Any]:
    return {
        "full_name": f"{first} {last}", "email": email, "category": category.label, "folder_path": folder_path,
        "extra_forms": list(extra_forms), "status": "pending",
    }


FOLDER_EXISTS_BY = "new client button (a folder for this client already exists)"

_MADE_NAMES = {
    "ncf-loa": "New Client Form + Letter of Authority envelope",
    "respondent": "Opponent Info Form envelope",
    "legal-aid": "Legal Aid Info Form envelope",
    "draft": "Outlook draft",
}


def _auto_send_note(pending_ref: str, made: Mapping[str, Any], client_email: str) -> str:
    try:
        from onboarding.pipeline import send_gate

        result = send_gate.arm_new_client_pack(
            pending_ref, str(made["draft_id"]), str(made.get("subject") or ""), client_email, web_link=str(made.get("web_link") or ""),
        )
    except Exception as exc:
        return f"Email: not set to send itself ({type(exc).__name__}); it is in Drafts for a person to send."
    if result is None:
        return "Email: in Drafts for a person to send (Case flow is on Manual)."
    if result.get("state") in ("armed", "already_armed"):
        return f"Email: sends itself at {result.get('sends_at') or 'the end of the countdown'} unless the draft is changed or SEND STOPPED is put on it."
    reasons = "; ".join(result.get("reasons") or []) or str(result.get("state") or "not armed")
    return f"Email: not set to send itself ({reasons}); it is in Drafts for a person to send."


class _LiveWrites:

    def __init__(self, *, resuming: bool = False) -> None:
        self.resuming = resuming
        self.notes: list[str] = []

    def folder(self, category: cats.Category, full_name: str, surname: str, *, pending_id: Any = None) -> Any:
        import graph_files

        from onboarding import pending_new_clients as pending

        try:
            made = graph_files.create_client_folder(category.parent_path, full_name, surname, use_existing=self.resuming)
        except graph_files.ClientFolderExists as exc:
            if self.resuming:
                pending.stop_work(int(pending_id), "Not finished: another folder for this client is in the way")
                raise NewClientError(f"{exc} Nothing more was made; the client is still on the waiting list, not finished.") from exc
            pending.cancel(int(pending_id), FOLDER_EXISTS_BY)
            raise NewClientError(f"{exc} Nothing was made.") from exc
        pending.set_stage(int(pending_id), "pack")
        if self.resuming:
            self.notes.append("Folder: the one the earlier press made was used, and any missing standard subfolder added.")
        return made

    def pending(
        self, *, first: str, last: str, email: str, category: cats.Category, folder_path: str,
        extra_forms: tuple[str, ...], by: str, request_id: str = "", phone: str = "",
    ) -> int:
        from onboarding import pending_new_clients as pending

        return pending.record(
            first_name=first, last_name=last, email=email, category_key=category.key, category_label=category.label,
            folder_path=folder_path, extra_forms=extra_forms, by=by, request_id=request_id, phone=phone,
        )

    def mail_client(self, given: Any) -> Any:
        if given is not None:
            return given
        from agents.onboarding_loa import graph_mail_client_from_env

        return graph_mail_client_from_env()

    def pack_draft(
        self, *, client_name: str, client_email: str, shared: Mapping[str, str], pending_id: Any, mail_client: Any,
        extra_forms: tuple[str, ...] = (), known: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        from onboarding import new_client_pack as pack
        from onboarding import pending_new_clients as pending

        existing: dict[str, str] | None = None
        if self.resuming:
            existing = {}
            existing.update(pack.envelopes_already_made(pending.ref(pending_id)))
            existing.update(dict(known or {}))
        made = pack.create_pack_draft(
            "ncf-loa",
            client_name=client_name,
            client_email=client_email,
            shared=shared,
            external_id=pending.ref(pending_id),
            mail_client=mail_client,
            recipient_confirmed=True,
            extra_forms=extra_forms,
            existing=existing,
            on_made=lambda key, value: pending.note_made(int(pending_id), key, value),
        )
        pending.attach_pack(int(pending_id), made)
        if "draft" not in set(made.get("reused") or []) and made.get("draft_id") and not made.get("address_warning"):
            made = {**made, "auto_send": _auto_send_note(pending.ref(pending_id), made, client_email)}
        if self.resuming:
            reused = set(made.get("reused") or [])
            for key in ("ncf-loa", *extra_forms, "draft"):
                how = "the one the earlier press made was used" if key in reused else "made now"
                self.notes.append(f"{_MADE_NAMES[key]}: {how}.")
        return {"documents": _documents(extra_forms), **made}


class _PreviewWrites:

    def __init__(self) -> None:
        self.plan: dict[str, Any] = {"drafts": [], "envelopes": [], "billing": []}
        self.notes: list[str] = []

    def folder(self, category: cats.Category, full_name: str, surname: str, *, pending_id: Any = None) -> dict[str, Any]:
        upper = surname.upper()
        self.plan["folder"] = {
            "path": f"{category.parent_path}/{full_name}",
            "book": category.folder,
            "subfolders": folder_map.folder_names(upper, None),
        }
        return {"errors": []}

    def pending(
        self, *, first: str, last: str, email: str, category: cats.Category, folder_path: str,
        extra_forms: tuple[str, ...], by: str, request_id: str = "", phone: str = "",
    ) -> None:
        self.plan["pending"] = _pending_plan(first, last, email, category, folder_path, extra_forms)
        self.plan["record"] = record_fields(f"{first} {last}", email, category, folder_path, phone)
        self.plan["pill"] = cats.PILL_LABELS.get(category.flag, category.flag)
        return None

    def mail_client(self, given: Any) -> None:
        return None

    def pack_draft(
        self, *, client_name: str, client_email: str, shared: Mapping[str, str], pending_id: Any, mail_client: Any,
        extra_forms: tuple[str, ...] = (), known: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        from onboarding import new_client_pack as pack

        payload = pack.build_draft_payload(
            "ncf-loa", client_name=client_name, client_email=client_email, signing_url=pack.PREVIEW_LINK,
            extra_links=[(key, pack.PREVIEW_LINK) for key in extra_forms],
        )
        self.plan["envelopes"].append({"documents": "New Client Form + Letter of Authority", "signer": client_email, "prefilled": dict(shared)})
        for key in extra_forms:
            self.plan["envelopes"].append({"documents": _FORM_NAMES[key], "signer": client_email, "prefilled": {}})
        documents = _documents(extra_forms)
        self.plan["drafts"].append({"documents": documents, "to": client_email, "subject": payload["subject"]})
        return {"documents": documents}


def start_new_client(
    *,
    first_name: str,
    last_name: str,
    email: str,
    category: str,
    send_rif: bool = False,
    send_laif: bool = False,
    by: str = "",
    address_checked: bool = False,
    preview: bool = False,
    mail_client: Any = None,
    request_id: str = "",
    phone: str = "",
) -> dict[str, Any]:
    first, last, address, chosen = validate(first_name, last_name, email, category)
    number = clean_phone(phone)
    full_name = f"{first} {last}"
    writes: Any = _PreviewWrites() if preview else _LiveWrites()

    from recipient_identity import NEEDS_CONFIRMATION, REFUSE, check_client_recipient

    folder_path = f"{chosen.parent_path}/{full_name}"
    extra_forms = tuple(key for key, wanted in (("respondent", send_rif), ("legal-aid", send_laif)) if wanted)
    from onboarding import pending_new_clients as pending

    rid = _clean(request_id)[:64]
    if not preview and rid:
        own = pending.by_request(rid)
        if own is not None:
            if not _same_press(own, full_name, address, chosen, extra_forms):
                raise NewClientError(
                    "This press was already used for different details. Close the form and start again; "
                    "an unfinished one can be finished from the waiting list. Nothing more was made."
                )
            return resume_new_client(int(own["pending_id"]), by=by, mail_client=mail_client)

    check = check_client_recipient(expected_names=[full_name], addresses=[address])
    if check.decision in (NEEDS_CONFIRMATION, REFUSE) and not address_checked:
        raise NewClientError(f"{check.reason} Check the address is the client's, then tick the box to go on.", needs_address_check=True)

    existing = _already_on_file(full_name, address)
    if existing:
        raise NewClientError("This client is already on file (same name or email). Open their record and read it. Nothing was made.")
    if not preview:
        waiting_ids = _already_waiting(full_name, address)
        if waiting_ids:
            if any(_unfinished(pending.get(pid)) for pid in waiting_ids):
                raise NewClientError(
                    "An earlier press for this client stopped before it finished. Open the waiting list and press Finish "
                    "(or Cancel it there). Nothing was made."
                )
            raise NewClientError(
                "This client is already waiting for their signed New Client Form (same name or email). Nothing was made."
            )
        legacy = pending.auto_cancelled_for(full_name, address, folder_path)
        if legacy is not None and _same_press(legacy, full_name, address, chosen, extra_forms):
            if pending.reopen_auto_cancelled(int(legacy["pending_id"])):
                return resume_new_client(int(legacy["pending_id"]), by=by, mail_client=mail_client)

    pending_id = writes.pending(
        first=first, last=last, email=address, category=chosen, folder_path=folder_path, extra_forms=extra_forms,
        by=_clean(by), request_id=rid, phone=number,
    )
    result = _run_steps(
        writes, pending_id=pending_id, stage="folder", first=first, last=last, address=address, chosen=chosen,
        folder_path=folder_path, extra_forms=extra_forms, mail_client=mail_client, known={},
    )
    if preview:
        return {"preview": True, "category": chosen.label, **writes.plan}
    return result


def start_manual_client(
    *,
    first_name: str,
    last_name: str,
    category: str,
    by: str,
    email: str = "",
    phone: str = "",
    middle_name: str = "",
    dob: str = "",
    nino: str = "",
    address_line1: str = "",
    address_line2: str = "",
    address_line3: str = "",
    address_line4: str = "",
    postcode: str = "",
    matter_details: str = "",
    address_checked: bool = False,
    preview: bool = False,
) -> dict[str, Any]:
    first, last = _clean(first_name), _clean(last_name)
    if not first or not last:
        raise NewClientError("Enter the client's first name and last name.")
    chosen = cats.BY_KEY.get(_clean(category))
    if chosen is None:
        raise NewClientError("Choose a matter.")
    editor = _clean(by)
    if not editor:
        raise NewClientError("Type your name first.")
    address = _clean(email).lower()
    if address and not _EMAIL_RE.match(address):
        raise NewClientError("That email address does not look right. Leave it blank or check it.")
    number = clean_phone(phone)
    full_name = f"{first} {last}"
    details = {
        "name_first": first,
        "name_last": last,
        **clean_manual_details(
            middle_name=middle_name, dob=dob, nino=nino, address_line1=address_line1, address_line2=address_line2,
            address_line3=address_line3, address_line4=address_line4, postcode=postcode, matter_details=matter_details,
        ),
    }
    if address:
        from recipient_identity import NEEDS_CONFIRMATION, REFUSE, check_client_recipient

        check = check_client_recipient(expected_names=[full_name], addresses=[address])
        if check.decision in (NEEDS_CONFIRMATION, REFUSE) and not address_checked:
            raise NewClientError(f"{check.reason} Check the address is the client's, then tick the box to go on.", needs_address_check=True)
    if _already_on_file(full_name, address):
        raise NewClientError("This client is already on file (same name or email). Open their record and read it. Nothing was made.")
    if _already_waiting(full_name, address):
        raise NewClientError(
            "This client is already waiting for their signed New Client Form (same name or email). Nothing was made."
        )

    folder_path = f"{chosen.parent_path}/{full_name}"
    if preview:
        upper = last.upper()
        return {
            "preview": True,
            "manual": True,
            "category": chosen.label,
            "folder": {
                "path": folder_path,
                "book": chosen.folder,
                "subfolders": folder_map.folder_names(upper, None),
            },
            "record": record_fields(full_name, address, chosen, folder_path, number, source=MANUAL_SOURCE, details=details),
            "pill": cats.PILL_LABELS.get(chosen.flag, chosen.flag),
            "envelopes": [],
            "drafts": [],
            "billing": [],
        }

    import graph_files

    try:
        folder = graph_files.create_client_folder(chosen.parent_path, full_name, last)
    except graph_files.ClientFolderExists as exc:
        raise NewClientError(f"{exc} Nothing was made.") from exc
    ids = create_records(full_name, address, chosen, folder_path, number, source=MANUAL_SOURCE, details=details)
    matter_id = str(ids["matter_id"])
    try:
        from vergil import client_edits

        client_edits.set_flag(matter_id=matter_id, flag_name=chosen.flag, is_set=True, set_by=editor)
    except Exception as exc:
        print(f"[new-client-button] category pill not set for matter {matter_id}: {type(exc).__name__}", file=sys.stderr)
    return {
        "created": True,
        "matter_id": matter_id,
        "person_id": ids["person_id"],
        "category": chosen.label,
        "folder": folder_path,
        "folder_errors": list((folder or {}).get("errors") or []) if isinstance(folder, Mapping) else [],
    }


def _same_press(
    row: Mapping[str, Any], full_name: str, email: str, chosen: cats.Category, extra_forms: tuple[str, ...]
) -> bool:
    return (
        str(row.get("full_name") or "").lower() == full_name.lower()
        and str(row.get("email") or "").lower() == email.lower()
        and str(row.get("category_key") or "") == chosen.key
        and sorted(row.get("extra_forms") or []) == sorted(extra_forms)
    )


def _unfinished(row: Mapping[str, Any] | None) -> bool:
    return bool(row) and row.get("status") == "pending" and str(row.get("stage") or "done") != "done"


_STOPPED_AT = {
    "folder": "the folder could not be made",
    "pack": "the forms and the Outlook draft could not be made",
}


def _run_steps(
    writes: Any, *, pending_id: Any, stage: str, first: str, last: str, address: str, chosen: cats.Category,
    folder_path: str, extra_forms: tuple[str, ...], mail_client: Any, known: Mapping[str, str],
) -> dict[str, Any]:
    from onboarding import pending_new_clients as pending

    full_name = f"{first} {last}"
    live = isinstance(writes, _LiveWrites)
    current = stage
    folder: Any = None
    try:
        if current == "folder":
            folder = writes.folder(chosen, full_name, last, pending_id=pending_id)
            current = "pack"
        client = writes.mail_client(mail_client)
        made = writes.pack_draft(
            client_name=full_name, client_email=address, shared={"first_name": first, "surname": last},
            pending_id=pending_id, mail_client=client, extra_forms=extra_forms, known=known,
        )
    except NewClientError:
        raise
    except Exception as exc:
        if live:
            pending.stop_work(
                int(pending_id),
                f"Not finished: {_STOPPED_AT.get(current, 'it stopped')} ({type(exc).__name__}). Press Finish to carry on.",
            )
        raise
    return {
        "pending_id": pending_id,
        "status": "pending",
        "matter_id": "",
        "folder": folder_path,
        "category": chosen.label,
        "folder_errors": list((folder or {}).get("errors") or []) if isinstance(folder, Mapping) else [],
        "drafts": [{"documents": made["documents"], "web_link": str(made.get("web_link") or ""), "auto_send": str(made.get("auto_send") or "")}],
        "resumed": bool(getattr(writes, "resuming", False)),
        "resumed_notes": list(writes.notes),
    }


def _matters_holding_folder(folder_path: str) -> list[str]:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT matter_id FROM dbo.matters WHERE LOWER(live_matter_folder) = LOWER(?)", folder_path)
        return [str(row[0]) for row in cur.fetchall()]


def resume_new_client(pending_id: int, *, by: str = "", mail_client: Any = None) -> dict[str, Any]:
    from onboarding import pending_new_clients as pending

    row = pending.get(int(pending_id))
    if row is None:
        raise NewClientError("That new client is not on the waiting list. Nothing was made.")
    chosen = cats.BY_KEY.get(str(row.get("category_key") or ""))
    if chosen is None:
        raise NewClientError("The waiting client's matter is not one the button knows. Nothing was made.")
    if row["status"] == "pending" and not _unfinished(row):
        return {
            "pending_id": int(row["pending_id"]), "status": "pending", "matter_id": "", "folder": row["folder_path"],
            "category": chosen.label, "folder_errors": [],
            "drafts": [{"documents": _documents(tuple(row.get("extra_forms") or ())), "web_link": str(row.get("draft_web_link") or "")}],
            "resumed": True,
            "resumed_notes": ["Nothing was left to do: the folder, the forms and the Outlook draft were already made."],
        }
    if row["status"] != "pending":
        raise NewClientError(f"That new client is {row['status']}, so there is nothing to finish. Nothing was made.")
    if _already_on_file(row["full_name"], row["email"]):
        raise NewClientError(
            "A client with this name or email is now on file. Open their record and read it. Nothing more was made."
        )
    if pending.holders_of_folder(row["folder_path"], int(row["pending_id"])) or _matters_holding_folder(row["folder_path"]):
        raise NewClientError("Another client's record holds this folder, so it is not this press's to finish. Nothing more was made.")
    if not pending.claim_work(int(row["pending_id"])):
        raise NewClientError("The earlier press is still working on this client. Wait a minute, then try again. Nothing more was made.")
    writes = _LiveWrites(resuming=True)
    return _run_steps(
        writes, pending_id=int(row["pending_id"]), stage=str(row["stage"]), first=row["first_name"], last=row["last_name"],
        address=row["email"], chosen=chosen, folder_path=row["folder_path"], extra_forms=tuple(row.get("extra_forms") or ()),
        mail_client=mail_client, known=pending.made_so_far(row),
    )


def create_returned_client(pending_id: int, *, db_path: Any = None) -> dict[str, Any]:
    from onboarding import pending_new_clients as pending

    row = pending.claim_for_creation(int(pending_id), db_path=db_path)
    if row is None:
        current = pending.get(int(pending_id), db_path=db_path) or {}
        return {"created": False, "status": current.get("status", "missing"), "matter_id": str(current.get("matter_id") or "")}
    chosen = cats.BY_KEY.get(str(row["category_key"]))
    try:
        if chosen is None:
            raise NewClientError("The pending client's matter is not one the button knows.")
        if _already_on_file(row["full_name"], row["email"]):
            raise NewClientError("A client with this name or email was put on file after the button was pressed.")
        number = str(row.get("phone") or "")
        ids = (
            create_records(row["full_name"], row["email"], chosen, row["folder_path"], number)
            if number
            else create_records(row["full_name"], row["email"], chosen, row["folder_path"])
        )
    except Exception as exc:
        why = str(exc) if isinstance(exc, NewClientError) else type(exc).__name__
        pending.release(int(pending_id), f"Not made when the form came back: {why}", db_path=db_path)
        raise
    matter_id = str(ids["matter_id"])
    pending.record_matter(int(pending_id), matter_id, db_path=db_path)

    try:
        from vergil import client_edits

        client_edits.set_flag(
            matter_id=matter_id, flag_name=chosen.flag, is_set=True,
            set_by=str(row.get("created_by") or "new client button"), db_path=db_path,
        )
        client_edits.set_flag(
            matter_id=matter_id, flag_name=cats.SOURCE_PRIVATE_FLAG, is_set=True,
            set_by=str(row.get("created_by") or "new client button"), db_path=db_path,
        )
    except Exception as exc:
        print(f"[new-client-button] category pill not set for matter {matter_id}: {type(exc).__name__}", file=sys.stderr)
    return {
        "created": True,
        "matter_id": matter_id,
        "person_id": ids["person_id"],
        "folder_path": row["folder_path"],
    }
