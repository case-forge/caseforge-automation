
from __future__ import annotations

import argparse
import base64
import csv
import datetime as dt
import hashlib
import hmac
import http.server
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import firm_profile
import name_match
from sql.client_name_resolver import surname_matches_within_one_edit
from graph_mail_safe_ops import GraphClient, GraphError, _must, set_message_hidden_state
from billing import ledger as billing_ledger
from agents import attachment_duplicate_guard
from agents import court_attachment_rules
from agents import email_filing_hold
import email_pdf_label
from field_shapes import is_unknown_placeholder
import csv_safe
import graph_files
from monitoring import folder_lint
import ops_db
from onboarding.casework_permissions import root_allows_casework
from env_bootstrap import load_repo_secrets, saved_by_label
from email_sorter_common import (
    any_chambers_domain_match,
    COURT_DOMAINS,
    REFERRALPARTNER_ADDRESSES,
    any_address_match,
    any_domain_match,
    has_client_case_signal,
    is_auto_reply,
    is_firm_sent,
    sent_items_folder_id,
    is_automatic_reply,
    is_ccms_allocation,
    is_client_solicitor_transfer,
    is_contact_centre,
    is_delivery_failure,
    is_drug_test,
    is_generic_vendor_marketing,
    is_filing_statement_of_service,
    is_gp,
    is_hospital_correspondence,
    is_junk_subject,
    is_legal_aid,
    is_newsletter,
    match_referral_source,
    is_opponent_counsel_context,
    is_police,
    is_process_server,
    is_school,
    is_work_experience,
    is_other_correspondence_route,
    match_other_correspondence_route,
    other_correspondence_folder_name,
)


PRINT_SCRIPT = TOOLS_DIR / "documents" / "print_email_to_pdf.py"
INDEX_PATH = REPO_ROOT / "artifacts" / "onedrive-index.json"
STATE_PATH = REPO_ROOT / "telemetry" / "email-print-archive" / "state.json"
REGISTER_JSONL = REPO_ROOT / "telemetry" / "email-print-archive" / "register.jsonl"
REGISTER_CSV = REPO_ROOT / "telemetry" / "email-print-archive" / "email-print-archive.csv"
TMP_ROOT = REPO_ROOT / "tmp" / "email-print-archive"
ROOT_MAIL_CATEGORIES = dict(graph_files.OWN_BOOK_ROOT_OWNERS)
MAIL_CATEGORY_ROOTS = {category: root for root, category in ROOT_MAIL_CATEGORIES.items()}
CASE_REF_RE = re.compile(r"\b[A-Z]{1,3}\d{2}[A-Z]\d{5}\b", re.IGNORECASE)
CCMS_SUBMISSION_CONFIRMATION_RE = re.compile(
    r"\bccms\s+submission\s+confirmation\b|\bccmssubmissions\s+confirmation\b",
    re.IGNORECASE,
)
CCMS_CLIENT_SURNAME_RE = re.compile(r"\bclient(?:['’`]?s)?\s+surname\s*:\s*([A-Za-z][A-Za-z' -]{0,80})", re.IGNORECASE)
LAA_APPLICATION_RECEIVED_RE = re.compile(r"\bwe(?:['’`]?ve| have)\s+received\s+your\s+application\b", re.IGNORECASE)
LAA_CONTEXT_RE = re.compile(r"\b(?:laaonline|legalservices\.gov\.uk|legal\s+aid\s+agency|\bLAA\b)\b", re.IGNORECASE)
WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'-]*")
PARTY_NAME_TOKEN_RE = r"[A-Za-z][A-Za-z'`’ʼ-]{1,}\*?"
PARTY_PAIR_RE = re.compile(
    rf"(?<![A-Za-z0-9])"
    rf"(?P<first>{PARTY_NAME_TOKEN_RE}(?:\s+{PARTY_NAME_TOKEN_RE}){{0,2}})"
    rf"\s*(?:[-–—]\s*)?(?<![A-Za-z0-9])(?i:v(?:s|ersus)?\.?)(?![A-Za-z0-9])\s*(?:[-–—]\s*)?"
    rf"(?P<second>{PARTY_NAME_TOKEN_RE}(?:\s+{PARTY_NAME_TOKEN_RE}){{0,2}})"
    rf"(?![A-Za-z0-9])"
)
PARTY_NAME_STOPWORDS = {
    "application",
    "allocation",
    "bundle",
    "case",
    "cao",
    "ccms",
    "client",
    "court",
    "documents",
    "donor",
    "donors",
    "draft",
    "email",
    "final",
    "find",
    "for",
    "fw",
    "fwd",
    "hearing",
    "kind",
    "manager",
    "matter",
    "miam",
    "nmo",
    "no",
    "notice",
    "number",
    "oo",
    "order",
    "our",
    "please",
    "pso",
    "re",
    "ref",
    "reference",
    "regards",
    "request",
    "service",
    "sio",
    "the",
    "your",
}
SEQUENCE_PREFIX_RE = re.compile(r"^(\d+)(?:\.\s|\[(?:in|out)\])")
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9 ._'&()-]+")
INVOICE_FEE_NOTE_RE = re.compile(r"\b(?:invoice|fee\s+note|fee-note|disbursement)s?\b", re.IGNORECASE)
DRAFT_ORDER_ATTACHMENT_RE = re.compile(r"\bdraft\b.{0,80}\border\b|\border\b.{0,80}\bdraft\b", re.IGNORECASE)
ATTENDANCE_NOTE_ATTACHMENT_RE = re.compile(r"\battendance\s+note\b|\bAN(?:\s|[-_.(])", re.IGNORECASE)
HEARING_FOLDER_RE = re.compile(r"\bhearing\b", re.IGNORECASE)
DATE_TOKEN_RE = re.compile(
    r"\b(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[./-]\d{1,2}[./-]\d{2,4})\b",
    re.IGNORECASE,
)
PROCESS_SERVER_INVOICE_SUBJECT_RE = re.compile(
    r"\binvoice\s+[A-Za-z0-9][A-Za-z0-9._/-]*\s+from\s+Express\s+Legal\s+Support\s+Ltd\b",
    re.IGNORECASE,
)
PROCESS_SERVER_SENDER_RE = re.compile(r"\b(?:example\s+process|process-server\.example|process-server\.example)\b", re.IGNORECASE)
PROCESS_SERVER_CLIENT_LABEL_RE = re.compile(
    r"\b(?:client(?:\s+name)?|client\s+being\s+billed|for\s+client|billed\s+to|bill\s+to)\b\s*[:\-]?\s*(?P<value>.*)$",
    re.IGNORECASE,
)
PROCESS_SERVER_CLIENT_STOP_RE = re.compile(
    r"\b(?:invoice|date|description|amount|fee|vat|total|net|gross|reference|ref|matter|case|applicant|respondent)\b.*$",
    re.IGNORECASE,
)
PERSON_NAME_RE = re.compile(r"\b[A-Z][A-Za-z'`-]+(?:\s+[A-Z][A-Za-z'`-]+){1,5}\b")
AMOUNT_RE = re.compile(r"(?:£|GBP\s*)\s*\d[\d,]*(?:\.\d{2})?", re.IGNORECASE)
DATE_RE = re.compile(
    r"\b(?:\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}-\d{2}-\d{2}|"
    r"\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{2,4})\b",
    re.IGNORECASE,
)
PLACEHOLDER_EMAIL_VALUES = {"[unknown]", "unknown", "n/a", "none", "null"}
PLACEHOLDER_ALIAS_KEYS = {"", "n a", "na", "n/a", "unknown", "not known", "[unknown]"}
FIRM_EMAIL_DOMAIN = "@example.org"
STRONG_MATTER_MATCH_REASONS = {
    "case_ref",
    "party_surnames",
    "party_surname_graph_folder",
    "email",
    "ccms_client_surname",
    "alias_full",
}
STRONG_NAME_MATCH_REASONS = {
    "case_ref",
    "party_surnames",
    "ccms_client_surname",
    "alias_full",
    "alias_tokens",
}
NAME_MATCH_REASONS = STRONG_NAME_MATCH_REASONS | {
    "alias",
    "alias_compact",
    "client_surname_party",
    "party_surname_graph_folder",
}
TRANSIENT_JOB_STATUSES = {408, 429, 500, 502, 503, 504}
TRANSIENT_JOB_ERROR_RE = re.compile(
    r"\b(?:408|429|500|502|503|504)\b|"
    r"\b(?:gateway\s+timeout|temporar(?:y|ily)\s+unavailable|timed?\s*out|timeout|"
    r"remote\s+end\s+closed|connection\s+(?:reset|aborted)|temporary\s+failure\s+in\s+name\s+resolution)\b",
    re.IGNORECASE,
)


POLL_ENV_GROUPS: tuple[tuple[str, ...], ...] = (
    ("GRAPH_TENANT_ID",),
    ("GRAPH_MAILBOX_UPN",),
    ("GRAPH_MAIL_CLIENT_ID", "GRAPH_CLIENT_ID"),
    ("GRAPH_MAIL_CLIENT_SECRET", "GRAPH_CLIENT_SECRET"),
    ("GRAPH_FILES_CLIENT_ID",),
    ("GRAPH_FILES_CLIENT_SECRET",),
    ("CASEFORGE_CLIENTDB_PG_URL", "AZURE_SQL_CONNECTION_STRING", "LOCAL_SQL_CONNECTION_STRING", "LOCAL_SQLITE_PATH"),
)
COMMAND_ENV_GROUPS: dict[str, tuple[tuple[str, ...], ...]] = {
    "poll": POLL_ENV_GROUPS,
    "daemon": POLL_ENV_GROUPS,
    "job": POLL_ENV_GROUPS,
    "renew-subscriptions": POLL_ENV_GROUPS + (("CASEFORGE_EMAIL_PRINT_WEBHOOK_URL",), ("CASEFORGE_GRAPH_WEBHOOK_CLIENT_STATE",)),
    "webhook-server": (("CASEFORGE_GRAPH_WEBHOOK_CLIENT_STATE",),),
}


SPECIAL_SUBJECT_LABELS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bnotice of hearing\b|\bNOH\b", re.IGNORECASE), "NOH from Court"),
    (re.compile(r"\brequest for counsel\b", re.IGNORECASE), "Request for counsel"),
    (re.compile(r"\bbrief to counsel\b", re.IGNORECASE), "Brief to counsel"),
    (re.compile(r"\bfurther brief to counsel\b", re.IGNORECASE), "Further brief to counsel"),
    (re.compile(r"\bstatement of service\b|\bSOAS\b", re.IGNORECASE), "Statement of service"),
    (re.compile(r"\bsealed order\b|\border attached\b|\bgeneral form of order\b", re.IGNORECASE), "Sealed order"),
    (re.compile(r"\bdraft order\b", re.IGNORECASE), "Draft order"),
    (re.compile(r"\bbundle\b", re.IGNORECASE), "Bundle"),
    (re.compile(r"\bfee note\b|\binvoice\b", re.IGNORECASE), "Fee note"),
    (re.compile(r"\blegal aid\b|\bLAA\b", re.IGNORECASE), "Legal aid"),
    (re.compile(r"\bpolice disclosure\b", re.IGNORECASE), "Police disclosure"),
    (re.compile(r"\bFL403\b", re.IGNORECASE), "FL403 filing"),
    (re.compile(r"\bC2\b", re.IGNORECASE), "C2 filing"),
    (re.compile(r"\bFP2\b", re.IGNORECASE), "FP2 filing"),
)

SUBJECT_STOPWORDS = {
    "and",
    "application",
    "client",
    "court",
    "family",
    "filing",
    "hearing",
    "matter",
    "please",
    "re",
    "regarding",
    "solicitors",
    "the",
    "example",
    "with",
    "your",
}


def _env_group_present(group: Sequence[str]) -> bool:
    return any(os.getenv(key, "").strip() for key in group)


def bootstrap_runtime_env(command: str = "poll") -> list[str]:

    groups = COMMAND_ENV_GROUPS.get(str(command or "poll"), POLL_ENV_GROUPS)
    if all(_env_group_present(group) for group in groups):
        return []
    return load_repo_secrets(repo_root=REPO_ROOT, required_keys=())


@dataclass
class MatterTarget:
    matter_id: str
    canonical_name: str
    live_matter_folder: str = ""
    aliases: set[str] = field(default_factory=set)
    emails: set[str] = field(default_factory=set)
    case_refs: set[str] = field(default_factory=set)
    folder_modified_utc: str = ""
    folder_last_seen_utc: str = ""
    respondent_emails: set[str] = field(default_factory=set)
    client_id: str = ""
    own_names: set[str] = field(default_factory=set)


@dataclass
class MatchResult:
    matter: MatterTarget | None
    reason: str
    score: int = 0
    candidates: tuple[str, ...] = ()
    detail: str = ""
    same_client_matters: tuple[str, ...] = ()


def normalise_text(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def normalise_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", normalise_text(value).lower()).strip()


def compact_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", normalise_text(value).lower())


def hash_value(value: str) -> str:
    raw = str(value or "").strip()
    return hashlib.sha1(raw.encode("utf-8")).hexdigest() if raw else ""


def is_matter_specific_email(value: str) -> bool:
    email = normalise_text(str(value or "")).lower()
    if not email or email in PLACEHOLDER_EMAIL_VALUES or is_unknown_placeholder(email):
        return False
    if email.endswith(FIRM_EMAIL_DOMAIN):
        return False
    return "@" in email


_ADDRESS_TOKEN_RE = re.compile(r"[^\s<>()\[\]{},;:\"|]+@[^\s<>()\[\]{},;:\"|]+")
_ADDRESS_EDGE_CHARS = ".'`*!?"


def normalise_email_address(value: str) -> str:
    email = normalise_text(str(value or "")).lower()
    if email.startswith("mailto:"):
        email = email[len("mailto:"):]
    return email.strip("<>").strip(_ADDRESS_EDGE_CHARS)


def addresses_in_text(text: str) -> set[str]:
    found: set[str] = set()
    for match in _ADDRESS_TOKEN_RE.finditer(str(text or "")):
        email = normalise_email_address(match.group(0))
        if "@" in email and not email.startswith("@") and not email.endswith("@"):
            found.add(email)
    return found


def _row_addresses(rows: Sequence[dict[str, Any]]) -> set[str]:
    found: set[str] = set()
    for row in rows or []:
        email = (row or {}).get("emailAddress") if isinstance(row, dict) else None
        if isinstance(email, dict):
            address = normalise_email_address(str(email.get("address") or ""))
            if address:
                found.add(address)
    return found


def message_addresses(message: dict[str, Any]) -> set[str]:
    found: set[str] = set()
    sources = [message]
    thread_root = message.get("_thread_root") if isinstance(message.get("_thread_root"), dict) else {}
    if thread_root:
        sources.append(thread_root)
    for source in sources:
        found |= addresses_in_text(str(source.get("subject") or ""))
        found |= addresses_in_text(str(source.get("bodyPreview") or ""))
        found |= _row_addresses([source.get("from") or {}, source.get("sender") or {}])
        found |= _row_addresses(source.get("toRecipients") or [])
        found |= _row_addresses(source.get("ccRecipients") or [])
    return found


def matter_email_hits(matter_emails: Iterable[str], addresses: set[str]) -> list[str]:
    return [
        email
        for email in sorted(matter_emails or ())
        if is_matter_specific_email(email) and normalise_email_address(email) in addresses
    ]


def is_matter_identity_alias(value: str) -> bool:
    raw = str(value or "")
    key = normalise_key(raw)
    compact = compact_key(raw)
    if key in PLACEHOLDER_ALIAS_KEYS or compact in PLACEHOLDER_ALIAS_KEYS or is_unknown_placeholder(raw):
        return False
    if "/" in raw or "\\" in raw:
        return False
    if any(
        token in key
        for token in (
            "company data",
            "clients live files",
            "nmo cao",
            "withdrawn cases",
            "concluded",
            "correspondence with",
            "correspondence-with",
        )
    ):
        return False
    return bool(compact and len(compact) >= 3)


def message_identity(message: dict[str, Any]) -> str:
    return str(message.get("internetMessageId") or message.get("id") or "").strip()


def recipients_blob(values: Sequence[dict[str, Any]]) -> str:
    parts: list[str] = []
    for row in values or []:
        email = (row or {}).get("emailAddress") or {}
        name = str(email.get("name") or "")
        address = str(email.get("address") or "")
        parts.append(f"{name} <{address}>" if name and address else (address or name))
    return "; ".join(part for part in parts if part)


def message_haystack(message: dict[str, Any]) -> str:
    parts = [
        str(message.get("subject") or ""),
        str(message.get("bodyPreview") or ""),
        recipients_blob([message.get("from") or {}]),
        recipients_blob([message.get("sender") or {}]),
        recipients_blob(message.get("toRecipients") or []),
        recipients_blob(message.get("ccRecipients") or []),
        str(message.get("internetMessageId") or ""),
        str(message.get("conversationId") or ""),
    ]
    thread_root = message.get("_thread_root") if isinstance(message.get("_thread_root"), dict) else {}
    if thread_root:
        parts.extend(
            [
                str(thread_root.get("subject") or ""),
                str(thread_root.get("bodyPreview") or ""),
                recipients_blob([thread_root.get("from") or {}]),
                recipients_blob([thread_root.get("sender") or {}]),
                recipients_blob(thread_root.get("toRecipients") or []),
                recipients_blob(thread_root.get("ccRecipients") or []),
            ]
        )
    return " | ".join(part for part in parts if part)


def matter_client_surname(matter: MatterTarget) -> str:
    tokens = normalise_key(matter.canonical_name).split()
    return tokens[-1] if tokens else ""


def _party_phrase_surname(value: str) -> str:
    tokens = [
        token
        for token in normalise_key(str(value or "").replace("*", " ")).split()
        if token and token not in PARTY_NAME_STOPWORDS
    ]
    return tokens[-1] if tokens and len(tokens[-1]) >= 3 else ""


def _identity_alias_variants(alias: str) -> list[str]:
    raw = normalise_text(alias)
    variants: list[str] = []
    for fragment in [raw, *re.split(r"\s+-\s+|-\s+|\s+--\s+|-\s+\*\*|\s+\*\*", raw, maxsplit=1)[:1]]:
        clean = normalise_text(fragment)
        if clean and clean not in variants:
            variants.append(clean)
    return variants


def party_pair_surnames(message_text: str) -> set[str]:
    surnames: set[str] = set()
    for match in PARTY_PAIR_RE.finditer(str(message_text or "")):
        first = _party_phrase_surname(match.group("first"))
        second = _party_phrase_surname(match.group("second"))
        if first and second:
            surnames.update({first, second})
    return {surname for surname in surnames if len(surname) >= 3}


def without_notice_parties(message: dict[str, Any]) -> tuple[str, str]:
    subject = normalise_text(str(message.get("subject") or ""))
    if "without notice" not in subject.lower():
        return "", ""
    match = PARTY_PAIR_RE.search(subject)
    if not match:
        return "", ""
    first, second = _party_phrase_surname(match.group("first")), _party_phrase_surname(match.group("second"))
    return (first, second if len(second) >= 3 else "") if len(first) >= 3 else ("", "")


def subject_parties(message: dict[str, Any]) -> tuple[str, str]:
    subject = normalise_text(str(message.get("subject") or ""))
    match = PARTY_PAIR_RE.search(subject)
    if not match:
        return "", ""
    first, second = _party_phrase_surname(match.group("first")), _party_phrase_surname(match.group("second"))
    return (first, second if len(second) >= 3 else "") if len(first) >= 3 else ("", "")


def without_notice_applicant_surname(message: dict[str, Any]) -> str:
    return without_notice_parties(message)[0]


def matter_alias_surnames(matter: MatterTarget) -> set[str]:
    surnames: set[str] = set()
    for alias in {matter.canonical_name, *matter.aliases}:
        for fragment in _identity_alias_variants(alias):
            tokens = normalise_key(fragment).split()
            if len(tokens) >= 2 and len(tokens[-1]) >= 3:
                surnames.add(tokens[-1])
    return surnames


def _party_surname_matches_matter_surname(party_surname: str, matter_surnames: set[str]) -> bool:
    if party_surname in matter_surnames:
        return True
    left = normalise_key(party_surname)
    return any(
        surname_matches_within_one_edit(left, normalise_key(matter_surname))
        for matter_surname in matter_surnames
    )


def party_surnames_match_matter(party_surnames: set[str], matter_surnames: set[str]) -> bool:
    if not party_surnames or not matter_surnames:
        return False
    if party_surnames.issubset(matter_surnames):
        return True
    if not (party_surnames & matter_surnames):
        return False
    return all(_party_surname_matches_matter_surname(party, matter_surnames) for party in party_surnames)


def party_surnames_match_recent_graph_folder(
    message: dict[str, Any],
    party_surnames: set[str],
    matter: MatterTarget,
) -> bool:
    if len(party_surnames) < 2:
        return False
    matter_surnames = matter_alias_surnames(matter)
    if not matter_surnames or party_surnames_match_matter(party_surnames, matter_surnames):
        return False
    if not (party_surnames & matter_surnames):
        return False
    bonus, _reasons = matter_folder_recency_bonus(message, matter)
    return bonus > 0


def ccms_submission_client_surname(message: dict[str, Any]) -> str:
    subject = str(message.get("subject") or "")
    if not CCMS_SUBMISSION_CONFIRMATION_RE.search(subject):
        return ""
    return client_surname_label(message)


def client_surname_label(message: dict[str, Any]) -> str:
    body = str(message.get("bodyPreview") or "")
    match = CCMS_CLIENT_SURNAME_RE.search(body)
    if not match:
        return ""
    surname = re.split(r"[\r\n]", match.group(1), maxsplit=1)[0]
    return normalise_key(surname).split()[0] if normalise_key(surname).split() else ""


def message_routing_meta(message: dict[str, Any]) -> dict[str, str]:
    return {
        "subject": str(message.get("subject") or ""),
        "body": str(message.get("bodyPreview") or ""),
        "from": recipients_blob([message.get("from") or {}, message.get("sender") or {}]),
        "to": recipients_blob(message.get("toRecipients") or []),
        "cc": recipients_blob(message.get("ccRecipients") or []),
        "bcc": recipients_blob(message.get("bccRecipients") or []),
    }


def normalise_email_route_text(value: str) -> str:
    return str(value or "").replace("’", "'").replace("`", "'")


def is_ccms_submission_confirmation_message(message: dict[str, Any]) -> bool:
    return bool(CCMS_SUBMISSION_CONFIRMATION_RE.search(str(message.get("subject") or "")))


def is_adjacent_laa_context_message(message: dict[str, Any]) -> bool:
    if is_ccms_submission_confirmation_message(message):
        return False
    meta = {key: normalise_email_route_text(value) for key, value in message_routing_meta(message).items()}
    haystack = " ".join(meta.values())
    if not LAA_CONTEXT_RE.search(haystack):
        return False
    if LAA_APPLICATION_RECEIVED_RE.search(haystack):
        return True
    return is_legal_aid(meta) or is_ccms_allocation(meta)


def message_datetime(message: dict[str, Any]) -> dt.datetime | None:
    direction = str(message.get("_direction") or "").lower()
    if direction == "in":
        raw = str(message.get("receivedDateTime") or message.get("sentDateTime") or "").strip()
    else:
        raw = str(message.get("sentDateTime") or message.get("receivedDateTime") or "").strip()
    if not raw:
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _parse_utc_datetime(value: str) -> dt.datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def matter_folder_recency_bonus(message: dict[str, Any], matter: MatterTarget) -> tuple[int, list[str]]:
    if not str(matter.folder_modified_utc or matter.folder_last_seen_utc or "").strip():
        return 0, []
    bonus = 12
    reasons = ["graph_folder_current"]
    folder_dt = _parse_utc_datetime(matter.folder_modified_utc) or _parse_utc_datetime(matter.folder_last_seen_utc)
    message_dt = message_datetime(message)
    if folder_dt is not None and message_dt is not None:
        age = message_dt - folder_dt
        if age <= dt.timedelta(days=45):
            bonus += 8
            reasons.append("graph_folder_recent")
        elif age <= dt.timedelta(days=180):
            bonus += 5
    return bonus, reasons


def party_is_respondent(row: dict[str, Any]) -> bool:
    role = str(row.get("party_role") or "").strip().lower()
    client_role = str(row.get("client_role") or "").strip().lower() or "applicant"
    return role == "respondent" and client_role != "respondent"


def _matter_target_from_rows(matter_id: str, rows: Sequence[dict[str, Any]]) -> MatterTarget | None:
    matter = str(matter_id or "").strip()
    if not rows:
        return None
    first = rows[0]
    target = MatterTarget(
        matter_id=str(first.get("matter_id") or matter),
        canonical_name=normalise_text(str(first.get("matter_name") or first.get("person_name") or matter)),
        live_matter_folder=normalise_text(str(first.get("live_matter_folder") or "")),
        client_id=str(first.get("primary_person_id") or "").strip(),
    )
    for row in rows:
        for field_name in ("matter_name", "person_name", "alias_text", "party_name"):
            value = normalise_text(str(row.get(field_name) or ""))
            if value and is_matter_identity_alias(value):
                target.aliases.add(value)
                if field_name != "party_name":
                    target.own_names.add(value)
        for field_name in ("email_primary", "party_email"):
            value = normalise_text(str(row.get(field_name) or "")).lower()
            if is_matter_specific_email(value):
                target.emails.add(value)
                if field_name == "party_email" and party_is_respondent(row):
                    target.respondent_emails.add(value)
        for field_name in ("company_reference", "ref_value", "ref_value_normalised"):
            for match in CASE_REF_RE.finditer(str(row.get(field_name) or "")):
                target.case_refs.add(match.group(0).upper())
    target.aliases.add(target.canonical_name)
    target.own_names.add(target.canonical_name)
    return target


def _matter_rows_sql(where: str = "") -> str:
    clause = f"WHERE {where}" if where else ""
    return f"""
        SELECT
            m.matter_id,
            m.primary_person_id,
            m.canonical_name AS matter_name,
            m.live_matter_folder,
            m.company_reference,
            p.canonical_name AS person_name,
            p.email_primary,
            pa.alias_text,
            mr.ref_value,
            mr.ref_value_normalised,
            mp.display_name AS party_name,
            mp.email_primary AS party_email,
            mp.role AS party_role,
            m.client_role AS client_role
        FROM matters m
        LEFT JOIN people p ON p.person_id = m.primary_person_id
        LEFT JOIN person_aliases pa ON pa.person_id = p.person_id
        LEFT JOIN matter_references mr ON mr.matter_id = m.matter_id
        LEFT JOIN matter_parties mp ON mp.matter_id = m.matter_id
        {clause}
    """


def _sql_details_for_matter(matter_id: str) -> MatterTarget | None:
    from clientdb_sql import get_connection

    matter = str(matter_id or "").strip()
    if not matter:
        return None
    where = "CAST(m.matter_id AS TEXT) = ?" if os.environ.get("LOCAL_SQLITE_PATH", "").strip() else "CAST(m.matter_id AS NVARCHAR(128)) = ?"
    sql = _matter_rows_sql(where)
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(sql, (matter,))
        cols = [col[0] for col in cursor.description]
        rows = [dict(zip(cols, row)) for row in cursor.fetchall()]
    return _matter_target_from_rows(matter, rows)


def _sql_all_matter_targets() -> list[MatterTarget]:
    from clientdb_sql import get_connection

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(_matter_rows_sql())
        cols = [col[0] for col in cursor.description]
        rows = [dict(zip(cols, row)) for row in cursor.fetchall()]
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        matter_id = str(row.get("matter_id") or "").strip()
        if matter_id:
            grouped.setdefault(matter_id, []).append(row)
    targets: list[MatterTarget] = []
    for matter_id, matter_rows in grouped.items():
        target = _matter_target_from_rows(matter_id, matter_rows)
        if target is not None:
            targets.append(target)
    return targets


def _meaningful_folder_aliases(matter: MatterTarget) -> list[str]:
    ignored = {"", "n a", "na", "n/a", "unknown", "not known", "[unknown]"}
    aliases: list[str] = []
    for alias in matter.aliases:
        key = normalise_key(alias)
        compact = re.sub(r"[^a-z0-9]+", "", key)
        if key in ignored or compact in ignored or is_unknown_placeholder(alias):
            continue
        if len(compact) < 4:
            continue
        aliases.append(key)
    return sorted(set(aliases), key=len, reverse=True)


def _folder_exists_in_index(path: str, index_items: Sequence[dict[str, Any]]) -> bool:
    wanted = normalise_graph_path(path)
    if not wanted:
        return False
    return any(
        row.get("type") == "folder" and normalise_graph_path(str(row.get("path") or "")) == wanted
        for row in index_items
    )


def _copy_matter_with_folder(matter: MatterTarget, folder_path: str) -> MatterTarget:
    return MatterTarget(
        matter_id=matter.matter_id,
        canonical_name=matter.canonical_name,
        live_matter_folder=normalise_graph_path(folder_path),
        aliases=set(matter.aliases),
        emails=set(matter.emails),
        case_refs=set(matter.case_refs),
        folder_modified_utc=matter.folder_modified_utc,
        folder_last_seen_utc=matter.folder_last_seen_utc or "onedrive-index",
        respondent_emails=set(matter.respondent_emails),
        client_id=matter.client_id,
        own_names=set(matter.own_names),
    )


def _email_print_permission_map() -> dict[str, bool | None]:
    from clientdb_sql import list_email_print_permissions

    permissions: dict[str, bool | None] = {}
    for row in list_email_print_permissions(include_closed=False):
        matter_id = str(row.get("matter_id") or "").strip()
        if not matter_id:
            continue
        raw = row.get("allow_email_print")
        permissions[matter_id] = None if raw is None else bool(raw)
    return permissions


def _root_print_folder_for_matter(matter: MatterTarget, index_items: Sequence[dict[str, Any]]) -> str:
    matter_path = resolve_matter_folder(matter, index_items)
    if not _folder_exists_in_index(matter_path, index_items):
        return ""
    return matter_path if root_allows_casework(matter_root_label(matter_path)) else ""


def load_allowed_matters(selected_client: str = "", index_items: Sequence[dict[str, Any]] | None = None) -> list[MatterTarget]:
    selected = normalise_key(selected_client)
    permissions = _email_print_permission_map()
    targets_by_id: dict[str, MatterTarget] = {}
    for matter_id, allowed in permissions.items():
        if allowed is False:
            continue
        detail = _sql_details_for_matter(matter_id)
        if detail is None:
            continue
        if selected:
            probes = {normalise_key(detail.matter_id), normalise_key(detail.canonical_name)}
            probes.update(normalise_key(alias) for alias in detail.aliases)
            if not any(selected in probe or probe in selected for probe in probes if probe):
                continue
        targets_by_id[detail.matter_id] = detail

    if index_items is not None:
        for detail in _sql_all_matter_targets():
            if permissions.get(detail.matter_id) is False or detail.matter_id in targets_by_id:
                continue
            folder_path = _root_print_folder_for_matter(detail, index_items)
            if not folder_path:
                continue
            if selected:
                probes = {normalise_key(detail.matter_id), normalise_key(detail.canonical_name)}
                probes.update(normalise_key(alias) for alias in detail.aliases)
                probes.add(normalise_key(folder_path))
                if not any(selected in probe or probe in selected for probe in probes if probe):
                    continue
            targets_by_id[detail.matter_id] = _copy_matter_with_folder(detail, folder_path)
    return list(targets_by_id.values())


def _resolve_contact_only_tie(
    scored: Sequence[tuple[int, MatterTarget, list[str]]],
) -> MatchResult | None:
    best_score = scored[0][0]
    tied = [item for item in scored if item[0] >= best_score - 15]
    named = [item for item in tied if set(item[2]) & STRONG_NAME_MATCH_REASONS]
    if len(named) != 1:
        return None
    if any(set(item[2]) & NAME_MATCH_REASONS for item in tied if item is not named[0]):
        return None
    score, matter, reasons = named[0]
    if score < 55:
        return None
    return MatchResult(matter, ",".join(sorted(set(reasons) | {"tie_break_contact_only"})), score)


CHILDREN_CASE_REF_RE = re.compile(r"[A-Z]{1,3}\d{2}P\d{5}\Z")
CHILDREN_MATTER_MARKER_RE = re.compile(
    r"\b(?:c100|cao|pso|sio|child arrangements?|prohibited steps|specific issue)\b",
    re.IGNORECASE,
)


def _matter_has_children_component(matter: MatterTarget) -> bool:
    for ref in matter.case_refs:
        if CHILDREN_CASE_REF_RE.match(str(ref or "").strip().upper()):
            return True
    leaf = re.split(r"[\\/]+", str(matter.live_matter_folder or "").rstrip("\\/"))[-1]
    blob = " ".join([matter.canonical_name, leaf, *sorted(matter.aliases)])
    return bool(CHILDREN_MATTER_MARKER_RE.search(blob))


def _matters_share_surname(first: MatterTarget, second: MatterTarget) -> bool:
    first_surnames = matter_alias_surnames(first)
    second_surnames = matter_alias_surnames(second)
    if not first_surnames or not second_surnames:
        return False
    return any(
        _party_surname_matches_matter_surname(surname, second_surnames)
        for surname in first_surnames
    )


def _resolve_drug_test_children_tie(
    message: dict[str, Any],
    scored: Sequence[tuple[int, MatterTarget, list[str]]],
) -> MatchResult | None:
    sender_fields = [
        blob
        for blob in (
            recipients_blob([message.get("from") or {}]),
            recipients_blob([message.get("sender") or {}]),
        )
        if blob
    ]
    if not sender_fields or not is_drug_test(sender_fields, ""):
        return None
    best_score = scored[0][0]
    tied = [item for item in scored if item[0] >= best_score - 15]
    if len(tied) < 2:
        return None
    children = [item for item in tied if _matter_has_children_component(item[1])]
    if len(children) != 1:
        return None
    score, matter, reasons = children[0]
    if score < 55:
        return None
    if not all(_matters_share_surname(matter, item[1]) for item in tied if item[1] is not matter):
        return None
    return MatchResult(matter, ",".join(sorted(set(reasons) | {"tie_break_drug_test_children"})), score)


def _resolve_invoice_multi_candidate_tie(
    message: dict[str, Any],
    scored: Sequence[tuple[int, MatterTarget, list[str]]],
) -> MatchResult | None:
    if not is_invoice_fee_note_message(message):
        return None
    best_score = scored[0][0]
    tied = [item for item in scored if item[0] >= best_score - 15]
    if len(tied) < 5:
        return None
    return MatchResult(None, "invoice_multi_candidate", best_score)


def is_folder_only_matter(matter: MatterTarget) -> bool:
    return str(matter.matter_id or "").startswith(("onedrive:", "folder:"))


def matter_folder_name_key(path: str) -> str:
    leaf = normalise_graph_path(path).rstrip("/").split("/")[-1]
    name = normalise_text(leaf)
    name = re.sub(r"\s*-\s*DV\s*Assist\s*$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"^\d{3}\.\s*", "", name)
    return normalise_key(normalise_text(name).strip(" -"))


def _resolve_sql_over_folder_only_tie(
    scored: Sequence[tuple[int, MatterTarget, list[str]]],
) -> MatchResult | None:
    best_score = scored[0][0]
    tied = [item for item in scored if item[0] >= best_score - 15]
    folder_only = [item for item in tied if is_folder_only_matter(item[1])]
    sql = [item for item in tied if not is_folder_only_matter(item[1])]
    if not folder_only or len({item[1].matter_id for item in sql}) != 1:
        return None
    score, matter, reasons = sql[0]
    sql_key = matter_folder_name_key(matter.live_matter_folder)
    if not sql_key:
        return None
    if any(matter_folder_name_key(item[1].live_matter_folder) != sql_key for item in folder_only):
        return None
    if score < 55:
        return None
    return MatchResult(matter, ",".join(sorted(set(reasons) | {"tie_break_sql_over_folder_only"})), score)


def same_client_matter_ids(matters: Sequence[MatterTarget]) -> tuple[str, ...]:
    ids = sorted({str(matter.matter_id) for matter in matters}, key=lambda value: (len(value), value))
    clients = {str(matter.client_id or "") for matter in matters}
    return tuple(ids) if len(ids) >= 2 and len(clients) == 1 and "" not in clients else ()


def message_case_refs(message: dict[str, Any]) -> set[str]:
    names = " ".join(str(row.get("name") or "") for row in message.get("_attachment_files") or [] if isinstance(row, dict))
    return {match.group(0).upper() for match in CASE_REF_RE.finditer(f"{message_haystack(message)} {names}")}


def matter_by_case_ref(message: dict[str, Any], matters: Sequence[MatterTarget]) -> MatterTarget | None:
    refs = message_case_refs(message)
    holders = {str(matter.matter_id): matter for matter in matters if refs & matter.case_refs}
    return next(iter(holders.values())) if len(holders) == 1 else None


def _resolve_same_client_tie(
    message: dict[str, Any],
    scored: Sequence[tuple[int, MatterTarget, list[str]]],
) -> MatchResult | None:
    best_score = scored[0][0]
    tied = [item for item in scored if item[0] >= best_score - 15]
    ids = same_client_matter_ids([item[1] for item in tied])
    if not ids:
        return None
    chosen = matter_by_case_ref(message, [item[1] for item in tied])
    if chosen is not None and best_score >= 55:
        reasons = next(item[2] for item in tied if item[1] is chosen)
        return MatchResult(chosen, ",".join(sorted(set(reasons) | {"case_ref", "same_client_case_ref"})), best_score)
    names = tuple(dict.fromkeys(item[1].canonical_name for item in tied))
    return MatchResult(
        None, "ambiguous", best_score, candidates=names,
        detail=f"One client, several matters fit: {', '.join(ids)}. A person picks the matter.",
        same_client_matters=ids,
    )


def _resolve_first_named_party_tie(
    message: dict[str, Any], scored: Sequence[tuple[int, MatterTarget, list[str]]], floor: int
) -> MatchResult | None:
    first_named, _second = subject_parties(message)
    if not first_named:
        return None
    fits = [
        item for item in scored
        if item[0] >= floor and party_surnames_match_matter({first_named}, matter_alias_surnames(item[1]))
    ]
    if len(fits) != 1:
        return None
    only_party_signals = {"alias", "party_surnames", "party_surname_graph_folder", "client_surname_party"}
    if any(set(item[2]) - only_party_signals for item in scored if item[0] >= floor and item is not fits[0]):
        return None
    score, matter, reasons = fits[0]
    return MatchResult(matter, ",".join(sorted(set(reasons) | {"first_named_party"})), score)


def _client_not_found(applicant: str, opponent: str) -> str:
    against = f" (against {opponent})" if opponent else ""
    return f"Client not found: no matter has the first-named party '{applicant}'{against}."


def _several_fit(candidates: Sequence[str], applicant: str, opponent: str) -> str:
    names = ", ".join(candidates)
    if applicant:
        against = f", against {opponent}" if opponent else ""
        return f"Several matters fit the first-named party '{applicant}'{against}: {names}. A person picks."
    return f"Several matters fit: {names}. A person picks."


def match_message_to_matter(message: dict[str, Any], matters: Sequence[MatterTarget]) -> MatchResult:
    haystack_raw = message_haystack(message)
    haystack_key = normalise_key(haystack_raw)
    haystack_compact = compact_key(haystack_raw)
    addresses = message_addresses(message)
    case_refs = {match.group(0).upper() for match in CASE_REF_RE.finditer(haystack_raw)}
    party_surnames = party_pair_surnames(haystack_raw)
    applicant_surname, opponent_surname = without_notice_parties(message)
    if applicant_surname:
        party_surnames = {applicant_surname}
    ccms_surname = ccms_submission_client_surname(message)
    scored: list[tuple[int, MatterTarget, list[str]]] = []
    for matter in matters:
        score = 0
        reasons: list[str] = []
        if ccms_surname and ccms_surname == matter_client_surname(matter):
            score += 80
            reasons.append("ccms_client_surname")
        matching_refs = case_refs & matter.case_refs
        if matching_refs:
            score += 120 + (10 * len(matching_refs))
            reasons.append("case_ref")
        if party_surnames and party_surnames_match_matter(party_surnames, matter_alias_surnames(matter)):
            score += 95
            reasons.append("party_surnames")
        elif party_surnames and party_surnames_match_recent_graph_folder(message, party_surnames, matter):
            score += 60
            reasons.append("party_surname_graph_folder")
            if matter_client_surname(matter) in party_surnames:
                score += 15
                reasons.append("client_surname_party")
        for _email in matter_email_hits(matter.emails, addresses):
            score += 90
            reasons.append("email")
        for alias in matter.aliases:
            for alias_variant in _identity_alias_variants(alias):
                alias_key = normalise_key(alias_variant)
                alias_compact = compact_key(alias_variant)
                if not alias_key:
                    continue
                tokens = alias_key.split()
                if ccms_surname and len(tokens) == 1 and alias_key == ccms_surname:
                    continue
                if alias_key in haystack_key:
                    score += 70 if len(tokens) >= 2 else 20
                    reasons.append("alias")
                    if len(tokens) >= 2:
                        reasons.append("alias_full")
                elif len(tokens) >= 2 and all(token in haystack_key.split() for token in tokens):
                    score += 55
                    reasons.append("alias_tokens")
                elif alias_compact and alias_compact in haystack_compact and len(alias_compact) >= 8:
                    score += 45
                    reasons.append("alias_compact")
        if score:
            owner_bonus, owner_reasons = owner_category_score(message, matter)
            score += owner_bonus
            reasons.extend(owner_reasons)
        if case_refs and not matching_refs and not (set(reasons) & STRONG_MATTER_MATCH_REASONS):
            score = 0
            reasons = []
        if score:
            bonus, bonus_reasons = matter_folder_recency_bonus(message, matter)
            score += bonus
            reasons.extend(bonus_reasons)
        if score:
            scored.append((score, matter, reasons))
    if not scored:
        if applicant_surname:
            return MatchResult(None, "unmatched", 0, detail=_client_not_found(applicant_surname, opponent_surname))
        return MatchResult(None, "unmatched", 0)
    scored.sort(key=lambda item: item[0], reverse=True)
    best = scored[0]
    if len(scored) > 1 and scored[1][0] >= best[0] - 15:
        resolved = _resolve_sql_over_folder_only_tie(scored)
        if resolved is None:
            resolved = _resolve_contact_only_tie(scored)
        if resolved is None:
            resolved = _resolve_drug_test_children_tie(message, scored)
        if resolved is None:
            resolved = _resolve_invoice_multi_candidate_tie(message, scored)
        if resolved is None:
            resolved = _resolve_same_client_tie(message, scored)
        if resolved is None:
            resolved = _resolve_first_named_party_tie(message, scored, best[0] - 15)
        if resolved is not None:
            return resolved
        tied = tuple(dict.fromkeys(item[1].canonical_name for item in scored if item[0] >= best[0] - 15))
        return MatchResult(None, "ambiguous", best[0], candidates=tied, detail=_several_fit(tied, applicant_surname, opponent_surname))
    if best[0] < 55:
        return MatchResult(None, "low_confidence", best[0], detail=_client_not_found(applicant_surname, opponent_surname) if applicant_surname else "")
    return MatchResult(best[1], ",".join(sorted(set(best[2]))), best[0])


def match_client_surname_to_matter(surname: str, matters: Sequence[MatterTarget]) -> MatchResult:
    surname_key = normalise_key(surname).split()
    wanted = surname_key[0] if surname_key else ""
    if not wanted:
        return MatchResult(None, "unmatched", 0)
    matches = [matter for matter in matters if matter_client_surname(matter) == wanted]
    if len(matches) == 1:
        return MatchResult(matches[0], "client_surname", 80)
    if len(matches) > 1:
        return MatchResult(None, "ambiguous", 80, same_client_matters=same_client_matter_ids(matches))
    return MatchResult(None, "unmatched", 0)


def adjacent_same_direction_messages(
    messages: Sequence[dict[str, Any]],
    current_index: int,
) -> Iterable[dict[str, Any]]:
    current = messages[current_index] if 0 <= current_index < len(messages) else {}
    direction = str(current.get("_direction") or "").lower()
    for step in (-1, 1):
        index = current_index + step
        while 0 <= index < len(messages):
            candidate = messages[index]
            candidate_direction = str(candidate.get("_direction") or "").lower()
            if direction and candidate_direction and candidate_direction != direction:
                index += step
                continue
            yield candidate
            break


def match_ccms_confirmation_from_adjacent_laa(
    message: dict[str, Any],
    messages: Sequence[dict[str, Any]],
    matters: Sequence[MatterTarget],
    current_index: int,
    *,
    max_minutes: int = 10,
) -> MatchResult:
    if not is_ccms_submission_confirmation_message(message):
        return MatchResult(None, "not_ccms_submission_confirmation", 0)
    current_at = message_datetime(message)
    if current_at is None or current_index < 0 or current_index >= len(messages):
        return MatchResult(None, "ccms_adjacent_laa_no_timestamp", 0)

    candidates: list[MatchResult] = []
    saw_ambiguous = False
    for neighbour in adjacent_same_direction_messages(messages, current_index):
        neighbour_at = message_datetime(neighbour)
        if neighbour_at is None:
            continue
        delta_minutes = abs((current_at - neighbour_at).total_seconds()) / 60
        if delta_minutes > max_minutes:
            continue
        if not is_adjacent_laa_context_message(neighbour):
            continue

        neighbour_match = match_message_to_matter(neighbour, matters)
        neighbour_surname = client_surname_label(neighbour)
        if neighbour_match.matter is not None:
            if neighbour_surname and neighbour_surname != matter_client_surname(neighbour_match.matter):
                saw_ambiguous = True
                continue
            candidates.append(
                MatchResult(
                    neighbour_match.matter,
                    f"ccms_adjacent_laa,{neighbour_match.reason}",
                    max(neighbour_match.score, 85),
                )
            )
            continue
        if neighbour_match.reason == "ambiguous":
            saw_ambiguous = True
            continue
        surname_match = match_client_surname_to_matter(neighbour_surname, matters)
        if surname_match.matter is not None:
            candidates.append(MatchResult(surname_match.matter, "ccms_adjacent_laa,client_surname", 85))
        elif surname_match.reason == "ambiguous":
            saw_ambiguous = True

    unique: dict[str, MatchResult] = {}
    for candidate in candidates:
        if candidate.matter is not None:
            unique[candidate.matter.matter_id] = candidate
    if len(unique) == 1:
        return next(iter(unique.values()))
    if len(unique) > 1 or saw_ambiguous:
        return MatchResult(None, "ambiguous", max((row.score for row in candidates), default=80))
    return MatchResult(None, "ccms_adjacent_laa_unmatched", 0)


def remove_reply_prefixes(subject: str) -> str:
    text = normalise_text(subject)
    while True:
        updated = re.sub(r"^(re|fw|fwd):\s*", "", text, flags=re.IGNORECASE)
        if updated == text:
            return text
        text = updated.strip()


def title_token(token: str) -> str:
    if token.isupper() and len(token) <= 5:
        return token
    return token[:1].upper() + token[1:].lower()


def classify_subject_label(subject: str, client_name: str, sender_category: str = "") -> str:
    text = remove_reply_prefixes(subject)
    for pattern, label in SPECIAL_SUBJECT_LABELS:
        if pattern.search(text):
            return label
    stripped = CASE_REF_RE.sub(" ", text)
    stripped = re.sub(r"\b\d{1,2}(?:st|nd|rd|th)?\b", " ", stripped, flags=re.IGNORECASE)
    stripped = re.sub(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b", " ", stripped)
    stripped = re.sub(r"\b\d{1,2}:\d{2}\b", " ", stripped)
    client_tokens = set(normalise_key(client_name).split())
    kept: list[str] = []
    for raw in WORD_RE.findall(stripped):
        probe = normalise_key(raw)
        if not probe or probe in SUBJECT_STOPWORDS or probe in client_tokens:
            continue
        kept.append(title_token(raw))
    if len(kept) >= 2:
        return " ".join(kept[:5])
    if sender_category == "Court":
        return "Court email"
    if sender_category == "Counsel":
        return "Counsel email"
    return "Email"


def safe_filename(value: str) -> str:
    cleaned = SAFE_FILENAME_RE.sub(" ", normalise_text(value))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if cleaned.lower() == "onedrive - example family law solicitors":
        return "Email"
    return cleaned[:140] or "Email"


def surname_label(client_name: str) -> str:
    tokens = normalise_text(client_name).split()
    return (tokens[-1] if tokens else "Client").title()


def load_onedrive_index(index_path: Path = INDEX_PATH, *, folders_only: bool = False) -> list[dict[str, Any]]:
    if index_path == INDEX_PATH:
        read = ops_db.list_onedrive_folders if folders_only else ops_db.list_onedrive_items
        rows = read()
        if rows:
            return rows
        if index_path.exists():
            ops_db.import_onedrive_index_json(index_path)
            rows = read()
            if rows:
                return rows
        return []
    if not index_path.exists():
        return []
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    return [row for row in data.get("items", []) or [] if isinstance(row, dict)]


def normalise_graph_path(path: str) -> str:
    return normalise_text(path).replace("\\", "/").strip("/")


def matter_root_label(path: str) -> str:
    clean = normalise_graph_path(path)
    marker = f"{firm_profile.load_profile().library_root}/"
    if clean.startswith(marker):
        return clean[len(marker) :].split("/", 1)[0]
    return clean.split("/", 1)[0] if clean else ""


def matter_root_category(path: str) -> str:
    return ROOT_MAIL_CATEGORIES.get(matter_root_label(path), "")


def message_owner_categories(message: dict[str, Any]) -> set[str]:
    return {
        str(category).strip()
        for category in (message.get("categories") or [])
        if str(category).strip() in MAIL_CATEGORY_ROOTS
    }


def matter_has_indexed_folder(matter: MatterTarget) -> bool:
    return bool(
        str(getattr(matter, "folder_last_seen_utc", "") or "").strip()
        or str(getattr(matter, "folder_modified_utc", "") or "").strip()
        or str(matter.matter_id or "").startswith("onedrive:")
    )


def owner_category_score(message: dict[str, Any], matter: MatterTarget) -> tuple[int, list[str]]:
    root_category = matter_root_category(matter.live_matter_folder)
    if not root_category or root_category not in message_owner_categories(message):
        return 0, []
    if not matter_has_indexed_folder(matter):
        return 0, ["owner_category_stale_folder_ignored"]
    return 45, [f"owner_category_{root_category.lower()}"]


def path_depth(path: str) -> int:
    return len([part for part in normalise_graph_path(path).split("/") if part])


def _top_level_index_folders(index_items: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    folders: list[dict[str, Any]] = []
    marker = f"{firm_profile.load_profile().library_root}/"
    for row in index_items:
        if row.get("type") != "folder":
            continue
        path = normalise_graph_path(str(row.get("path") or ""))
        if not path.startswith(marker):
            continue
        parts = [part for part in path[len(marker) :].split("/") if part]
        if len(parts) != 2:
            continue
        folders.append({**row, "path": path})
    return folders


def resolve_matter_folder(matter: MatterTarget, index_items: Sequence[dict[str, Any]]) -> str:
    wanted = normalise_graph_path(matter.live_matter_folder)
    folders = _top_level_index_folders(index_items)
    if wanted:
        for row in folders:
            if normalise_graph_path(str(row.get("path") or "")) == wanted:
                return normalise_graph_path(str(row.get("path") or ""))
    own = [n for n in (matter.own_names or {matter.canonical_name}) if not is_unknown_placeholder(n)]
    matches: list[str] = []
    for row in folders:
        if any(name_match.folder_carries_name(str(row.get("name") or ""), name) for name in own):
            matches.append(normalise_graph_path(str(row.get("path") or "")))
    unique_matches = sorted(set(matches))
    if len(unique_matches) == 1:
        return unique_matches[0]
    return wanted


_CORRESPONDENCE_WITH_COURT_RE = re.compile(r"correspondences? with court\b")
_CORRESPONDENCE_WITH_COUNSEL_RE = re.compile(r"correspondences? with counsel\b")
_ANOTHER_PARTYS_CORRESPONDENCE_RE = re.compile(r"correspondences? with \w")


_SURNAMED_CORRESPONDENCE_RE = re.compile(
    r"^correspondences?[-\s]+with[-\s]+(?:client|counsel|court|laa|other[-\s]+side|process[-\s]+server)[-\s]+(\S.*)$",
    re.IGNORECASE,
)
OTHERS_FOLDER = "Correspondence-with-Others"


def others_folder_name(matter_path: str, index_items: Sequence[dict[str, Any]]) -> str:
    base = normalise_graph_path(matter_path)
    for row in index_items:
        if row.get("type") != "folder":
            continue
        path = normalise_graph_path(str(row.get("path") or ""))
        if path.startswith(base + "/") and path_depth(path) == path_depth(base) + 1:
            found = _SURNAMED_CORRESPONDENCE_RE.match(str(row.get("name") or path.rsplit("/", 1)[-1]))
            if found:
                return f"{OTHERS_FOLDER}-{found.group(1).strip()}"
    return OTHERS_FOLDER


def _folder_in_index(path: str, index_items: Sequence[dict[str, Any]]) -> bool:
    wanted = normalise_graph_path(path).lower()
    return any(row.get("type") == "folder" and normalise_graph_path(str(row.get("path") or "")).lower() == wanted for row in index_items)


def ensure_others_target_folder(
    matter: MatterTarget,
    matter_path: str,
    target_folder: str,
    index_items: Sequence[dict[str, Any]],
    access_token: str,
    *,
    dry_run: bool,
) -> dict[str, Any]:
    target = normalise_graph_path(target_folder)
    if _folder_in_index(target, index_items):
        return {"action": "exists", "path": target}
    from onboarding.pipeline import billed

    is_billed, why = billed.is_billed(matter.matter_id, matter_path, target)
    if is_billed:
        return {"action": "held_billed", "path": target, "why": why}
    if dry_run:
        return {"action": "would_create", "path": target}
    parent, _, name = target.rpartition("/")
    if not graph_path_exists(target, access_token):
        try:
            result = graph_files.create_folder(parent, name, access_token=access_token)
        except RuntimeError as exc:
            if "already exists" not in str(exc).lower():
                raise
            result = graph_files.metadata(target, access_token=access_token)
        created = {"action": "created", "path": target, "id": str((result or {}).get("id") or "")}
    else:
        created = {"action": "exists", "path": target}
    if isinstance(index_items, list):
        index_items.append({"type": "folder", "path": target, "name": name})
    return created


def choose_correspondence_folder(
    matter_path: str,
    category: str,
    index_items: Sequence[dict[str, Any]],
) -> str:
    base = normalise_graph_path(matter_path)
    base_depth = path_depth(base)
    candidates: list[tuple[int, str]] = []
    court = category == "Court"
    counsel = category == "Counsel"
    client = category == "Client"
    process_server = category == "Process Server"
    other_side = category == "Other Side"
    others = category == "Others"
    gp = category == "GP"
    school = category == "School"
    police = category == "Police"
    hospital = category == "Hospital"
    other_correspondence = is_other_correspondence_route(category)
    other_folder_name = normalise_key(other_correspondence_folder_name(category)) if other_correspondence else ""
    other_route_key = normalise_key(category) if other_correspondence else ""
    legal_aid = category in {"Legal Aid", "LAA", "CCMS Allocation", "Legal Aid Confirmation"}
    source_specific = process_server or other_side or others or legal_aid or gp or school or police or hospital or other_correspondence
    for row in index_items:
        if row.get("type") != "folder":
            continue
        path = normalise_graph_path(str(row.get("path") or ""))
        if not path.startswith(base + "/"):
            continue
        name = normalise_key(str(row.get("name") or ""))
        direct_bonus = 100 if path_depth(path) == base_depth + 1 else 0
        if source_specific:
            direct_bonus = 0
        score = direct_bonus
        if court and _CORRESPONDENCE_WITH_COURT_RE.match(name):
            score += 110
        elif counsel and _CORRESPONDENCE_WITH_COUNSEL_RE.match(name):
            score += 110
        elif (court or counsel) and _ANOTHER_PARTYS_CORRESPONDENCE_RE.match(name):
            score = 0
        elif process_server and "process server" in name and name.startswith("correspondence"):
            score += 110
        elif other_side and "other side" in name and name.startswith("correspondence"):
            score += 110
        elif others and name.startswith("correspondence") and re.search(r"\bothers\b", name):
            score += 110
        elif gp and "gp" in name and name.startswith("correspondence"):
            score += 110
        elif school and "school" in name and name.startswith("correspondence"):
            score += 110
        elif police and "police" in name and name.startswith("correspondence"):
            score += 110
        elif hospital and "hospital" in name and name.startswith("correspondence"):
            score += 110
        elif hospital and "hospital" in name:
            score += 90
        elif other_correspondence and other_route_key and other_route_key in name and name.startswith("correspondence"):
            score += 110
        elif other_correspondence and other_folder_name and other_folder_name in name:
            score += 130
        elif other_correspondence and other_route_key and other_route_key in name:
            score += 130
        elif legal_aid and (name.startswith("correspondence with laa") or name.startswith("correspondences with laa") or "legal aid" in name):
            score += 110
        elif legal_aid and "laa" in name and name.startswith("correspondence"):
            score += 105
        elif client and name.startswith("correspondence with client"):
            score += 110
        elif client and any(token in name for token in ("laa", "court", "counsel", "process server", "other side", "others", "hospital")):
            score = 0
        elif not court and not source_specific and name.startswith("correspondences"):
            score += 80
        elif not source_specific and name.startswith("correspondence"):
            score += 40
        if score > direct_bonus:
            candidates.append((score, path))
    if not candidates:
        if court:
            suffix = "Correspondence with Court"
        elif counsel:
            suffix = "Correspondence with Counsel"
        elif process_server:
            suffix = "Correspondence with Process Server"
        elif other_side:
            suffix = "Correspondence with Other Side"
        elif others:
            suffix = others_folder_name(base, index_items)
        elif gp:
            suffix = "Correspondence with GP"
        elif school:
            suffix = "Correspondence with School"
        elif police:
            suffix = "Correspondence with Police"
        elif hospital:
            suffix = "Correspondence with Hospital"
        elif other_correspondence:
            suffix = f"Correspondence with {category}"
        elif legal_aid:
            suffix = "Correspondence with LAA"
        elif client:
            suffix = "Correspondence with Client"
        else:
            suffix = "Correspondences"
        return f"{base}/{suffix}"
    candidates.sort(key=lambda item: (item[0], -path_depth(item[1])), reverse=True)
    return candidates[0][1]


def choose_invoice_fee_note_folder(
    matter_path: str,
    matter: MatterTarget,
    index_items: Sequence[dict[str, Any]],
) -> str:
    base = normalise_graph_path(matter_path)
    base_depth = path_depth(base)
    surname = normalise_key(surname_label(matter.canonical_name))
    candidates: list[tuple[int, str]] = []
    for row in index_items:
        if row.get("type") != "folder":
            continue
        path = normalise_graph_path(str(row.get("path") or ""))
        if not path.startswith(base + "/"):
            continue
        name = normalise_key(str(row.get("name") or ""))
        if "invoice" in name and ("fee note" in name or "fee notes" in name):
            score = 130
        elif "fee note" in name or "fee notes" in name:
            score = 110
        elif "invoice" in name:
            score = 95
        else:
            continue
        score += 100 if path_depth(path) == base_depth + 1 else 0
        if surname and surname in name:
            score += 20
        candidates.append((score, path))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: (item[0], -path_depth(item[1])), reverse=True)
    return candidates[0][1]


def invoice_fee_note_folder(root_path: str, client_name: str) -> str:
    surname = surname_label(client_name).upper()
    return normalise_graph_path(f"{root_path}/Invoices-and-Fee-Notes-{surname}")


def _sender_address(message: dict[str, Any]) -> str:
    for field in ("from", "sender"):
        row = message.get(field)
        if not isinstance(row, dict):
            continue
        email = row.get("emailAddress")
        if isinstance(email, dict):
            address = normalise_text(str(email.get("address") or "")).lower()
            if address:
                return address
    return ""


def is_sent_message(message: dict[str, Any]) -> bool:
    direction = normalise_key(str(message.get("_direction") or ""))
    if direction in {"out", "sent", "sentitems"}:
        return True
    if direction in {"in", "inbox"}:
        return False
    return is_firm_sent(message)


OUR_OWN_ATTACHMENT = "our_own_attachment"


def own_attachments_not_saved(client: GraphClient, message: dict[str, Any]) -> list[dict[str, str]]:
    if not bool(message.get("hasAttachments")):
        return []
    try:
        quoted = urllib.parse.quote(str(message.get("id") or ""), safe="")
        payload = client.graph("GET", client.mailbox_path(f"/messages/{quoted}/attachments"), params={"$select": "id,name,isInline"})
    except Exception:
        return []
    return [
        {"name": safe_filename(str(row.get("name") or "attachment")), "action": "skip", "reason": OUR_OWN_ATTACHMENT}
        for row in (payload or {}).get("value", []) or []
        if isinstance(row, dict) and not bool(row.get("isInline"))
    ]


def _direct_folder_candidates(matter_path: str, index_items: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    base = normalise_graph_path(matter_path)
    base_depth = path_depth(base)
    rows: list[dict[str, str]] = []
    for row in index_items:
        if row.get("type") != "folder":
            continue
        path = normalise_graph_path(str(row.get("path") or ""))
        if not path.startswith(base + "/") or path_depth(path) != base_depth + 1:
            continue
        rows.append({"path": path, "name": str(row.get("name") or path.rsplit("/", 1)[-1])})
    return rows


def _choose_standard_folder(
    matter_path: str,
    matter: MatterTarget,
    index_items: Sequence[dict[str, Any]],
    *,
    required_tokens: Sequence[str],
    fallback_base: str,
) -> str:
    surname = normalise_key(surname_label(matter.canonical_name))
    candidates: list[tuple[int, str]] = []
    for row in _direct_folder_candidates(matter_path, index_items):
        name_key = normalise_key(row["name"])
        if not all(token in name_key for token in required_tokens):
            continue
        score = 100 + (20 if surname and surname in name_key else 0)
        candidates.append((score, row["path"]))
    if candidates:
        candidates.sort(reverse=True)
        return candidates[0][1]
    suffix = f"{fallback_base} - {surname_label(matter.canonical_name).upper()}"
    return f"{normalise_graph_path(matter_path)}/{suffix}"


def choose_client_docs_folder(matter_path: str, matter: MatterTarget, index_items: Sequence[dict[str, Any]]) -> str:
    return _choose_standard_folder(
        matter_path,
        matter,
        index_items,
        required_tokens=("client", "docs"),
        fallback_base="Client's Docs",
    )


def choose_court_orders_folder(matter_path: str, matter: MatterTarget, index_items: Sequence[dict[str, Any]]) -> str:
    return _choose_standard_folder(
        matter_path,
        matter,
        index_items,
        required_tokens=("court", "orders"),
        fallback_base="Court Orders",
    )


def _parse_date_token(token: str) -> str:
    value = str(token or "").strip()
    if not value:
        return ""
    formats = ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y", "%d.%m.%Y", "%d.%m.%y", "%d-%m-%Y", "%d-%m-%y")
    for fmt in formats:
        try:
            return dt.datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def _date_tokens_from_text(value: str) -> list[str]:
    dates: list[str] = []
    for match in DATE_TOKEN_RE.finditer(str(value or "")):
        parsed = _parse_date_token(match.group(0))
        if parsed and parsed not in dates:
            dates.append(parsed)
    return dates


def choose_hearing_folder(
    matter_path: str,
    message: dict[str, Any],
    attachment: dict[str, Any],
    index_items: Sequence[dict[str, Any]],
) -> str:
    folders = [
        row
        for row in _direct_folder_candidates(matter_path, index_items)
        if HEARING_FOLDER_RE.search(row["name"])
    ]
    if not folders:
        return ""
    text = " ".join(
        [
            str(attachment.get("name") or ""),
            str(message.get("subject") or ""),
            str(message.get("bodyPreview") or ""),
            str(message.get("receivedDateTime") or ""),
            str(message.get("sentDateTime") or ""),
        ]
    )
    dates = _date_tokens_from_text(text)
    from hearing_calendar import hearing_dates

    for date_value in dates:
        compact = date_value.replace("-", "")
        for row in folders:
            name_key = normalise_key(row["name"])
            year_first = hearing_dates.year_first_start(row["name"])
            if year_first is not None and year_first[0].isoformat() == date_value:
                return row["path"]
            if date_value in row["name"] or compact in name_key.replace(" ", ""):
                return row["path"]
    return folders[0]["path"] if len(folders) == 1 else ""


def _folder_is_for_day(name: str, day: Any) -> bool:
    if day is None:
        return False
    return graph_files.folder_kind(name).date == day


def next_hearing_folder(
    matter: MatterTarget,
    matter_path: str,
    index_items: Sequence[dict[str, Any]],
    *,
    today: dt.date | None = None,
) -> str:
    matter_id_text = str(matter.matter_id or "").strip()
    if not matter_id_text.isdigit():
        return ""
    try:
        from folder_surname import folder_surname
        from hearing_calendar import hearing_dates, hearing_store

        day = today or hearing_store.london_today()
        rows = hearing_store.list_hearings(day.isoformat(), "2100-01-01", matter_id=int(matter_id_text))
        if not rows:
            return ""
        label = hearing_dates.folder_label(rows[0])
        if not label:
            return ""
        surname = folder_surname(matter.canonical_name)
        first_day = (hearing_dates.span_days(rows[0]) or [None])[0]
        name = hearing_dates.folder_name(rows[0], surname)
    except Exception:
        return ""
    for row in _direct_folder_candidates(matter_path, index_items):
        if HEARING_FOLDER_RE.search(row["name"]) and (
            row["name"].startswith(label) or _folder_is_for_day(row["name"], first_day)
        ):
            return row["path"]
    return f"{normalise_graph_path(matter_path)}/{name}"


_ZIP_MAGIC_B64 = "UEsDB"


def is_zip_file_attachment(attachment: dict[str, Any]) -> bool:
    name = str(attachment.get("name") or "").lower()
    content_type = str(attachment.get("content_type") or attachment.get("contentType") or "").lower()
    if name.endswith(".zip") or "zip" in content_type:
        return True
    return not name and str(attachment.get("content_bytes") or attachment.get("contentBytes") or "").startswith(_ZIP_MAGIC_B64)


def is_referral_bundle(message: dict[str, Any], attachment: dict[str, Any]) -> bool:
    if not is_zip_file_attachment(attachment):
        return False
    meta = message_routing_meta(message)
    return bool(match_referral_source([meta["from"], meta["to"], meta["cc"], meta["bcc"]]))


def choose_preliminary_docs_folder(matter_path: str, matter: MatterTarget, index_items: Sequence[dict[str, Any]]) -> str:
    return _choose_standard_folder(
        matter_path,
        matter,
        index_items,
        required_tokens=("preliminary", "docs"),
        fallback_base="Preliminary Docs",
    )


def message_rule_id(message: dict[str, Any]) -> str:
    from mail_intake import classifier

    try:
        return ",".join(classifier.deterministic_route(message).reasons)
    except Exception:
        return ""


def attachment_archive_target(
    *,
    message: dict[str, Any],
    attachment: dict[str, Any],
    matter: MatterTarget,
    matter_path: str,
    category: str,
    index_items: Sequence[dict[str, Any]],
    email_folder: str = "",
) -> tuple[str, str]:
    name = str(attachment.get("name") or "")
    if is_referral_bundle(message, attachment):
        return choose_preliminary_docs_folder(matter_path, matter, index_items), "referral_bundle_intake"
    if category == "Legal Aid" and "client_legal_aid_application" in message_rule_id(message).split(","):
        return choose_correspondence_folder(matter_path, category, index_items), "legal_aid_application_attachment"
    if category in {"Court", "Counsel"} and DRAFT_ORDER_ATTACHMENT_RE.search(name):
        hearing_folder = choose_hearing_folder(matter_path, message, attachment, index_items)
        if hearing_folder:
            return hearing_folder, "draft_order_hearing"
        hearing_folder = next_hearing_folder(matter, matter_path, index_items)
        if hearing_folder:
            return hearing_folder, "draft_order_next_hearing"
    if category == "Counsel" and ATTENDANCE_NOTE_ATTACHMENT_RE.search(name):
        hearing_folder = choose_hearing_folder(matter_path, message, attachment, index_items)
        if hearing_folder:
            return hearing_folder, "attendance_note_hearing"
        hearing_folder = next_hearing_folder(matter, matter_path, index_items)
        if hearing_folder:
            return hearing_folder, "attendance_note_next_hearing"
    if category == "Court":
        return choose_court_orders_folder(matter_path, matter, index_items), "court_attachment"
    follows_email = email_folder or choose_correspondence_folder(matter_path, category, index_items)
    if is_invoice_fee_note_attachment(attachment) and category != "Client":
        return choose_invoice_fee_note_folder(matter_path, matter, index_items) or follows_email, "invoice_fee_note_attachment"
    if category == "Drug Test Labs":
        return follows_email, "drug_test_attachment"
    if category == "Other Side":
        return _existing_folder_of_kind(matter_path, index_items, "other_sides_docs") or follows_email, "other_side_attachment"
    if folder_lint.is_client_statement_name(name) and name.rpartition(".")[2].lower() in CLIENT_STATEMENT_EXTENSIONS:
        return choose_client_docs_folder(matter_path, matter, index_items), "client_statement_attachment"
    if folder_lint.classify_file_destination(name) == "laa_evidence":
        laa_evidence = _existing_folder_of_kind(matter_path, index_items, "laa_evidence")
        if laa_evidence:
            return laa_evidence, "laa_evidence_attachment"
    return follows_email, "attachment_follows_email"


CLIENT_STATEMENT_EXTENSIONS = frozenset({"doc", "docx", "pdf"})


def _existing_folder_of_kind(matter_path: str, index_items: Sequence[dict[str, Any]], kind: str) -> str:
    for row in _direct_folder_candidates(matter_path, index_items):
        if graph_files.folder_kind(row["name"]).kind == kind:
            return row["path"]
    return ""


def next_sequence_number(target_folder: str, index_items: Sequence[dict[str, Any]], allocated: dict[str, int]) -> int:
    folder = normalise_graph_path(target_folder)
    highest = allocated.get(folder, 0)
    for row in index_items:
        if row.get("type") != "file":
            continue
        path = normalise_graph_path(str(row.get("path") or ""))
        if not path.startswith(folder + "/"):
            continue
        remainder = path[len(folder) + 1 :]
        if "/" in remainder:
            continue
        match = SEQUENCE_PREFIX_RE.match(str(row.get("name") or remainder))
        if match:
            highest = max(highest, int(match.group(1)))
    next_value = highest + 1
    allocated[folder] = next_value
    return next_value


def classify_message_category(message: dict[str, Any]) -> str:
    from mail_intake import classifier

    try:
        route = classifier.deterministic_route(message).route
        if route in classifier.JUNK_ROUTES or route in {"Review", ""}:
            route = classifier.sender_class_route(message) or "Client"
    except Exception:
        return "Client"
    return classifier.file_category_for_route(route)


def no_file_reason(message: dict[str, Any]) -> str:
    meta = {key: normalise_email_route_text(value) for key, value in message_routing_meta(message).items()}
    subject = meta["subject"]
    if is_delivery_failure(meta):
        return ""
    if is_newsletter(subject):
        return "newsletter"
    if is_junk_subject(subject) or is_generic_vendor_marketing(meta):
        return "junk"
    if is_work_experience(meta) and not has_client_case_signal(meta):
        return "work_experience"
    return ""


def mark_message_no_file(
    client: GraphClient,
    message: dict[str, Any],
    *,
    key: str,
    reason: str,
    dry_run: bool,
) -> dict[str, Any]:
    message_id = str(message.get("id") or "").strip()
    payload = {
        "schema": "caseforge.email-print-archive.v1",
        "saved_by": saved_by_label(),
        "message_key_hash": key,
        "action": "no_file",
        "reason": reason,
        "updated_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    if not dry_run and message_id:
        set_message_hidden_state(client, message_id, "email-print-archive", payload)
    return payload


def _message_timestamp_for_filename(message: dict[str, Any]) -> str:
    raw = str(message.get("sentDateTime") or message.get("receivedDateTime") or "").strip()
    if str(message.get("_direction") or "").lower() == "in":
        raw = str(message.get("receivedDateTime") or message.get("sentDateTime") or "").strip()
    if not raw:
        return ""
    try:
        stamp = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return stamp.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H%M")
    except Exception:
        return raw[:16].replace("T", " ").replace(":", "")


def _message_label_context(message: dict[str, Any], category: str) -> str:
    sender = message.get("from") or message.get("sender") or {}
    email = sender.get("emailAddress") if isinstance(sender, dict) else {}
    return "\n".join(
        part
        for part in (
            f"Subject: {str(message.get('subject') or '').strip()}",
            f"Preview: {str(message.get('bodyPreview') or '').strip()}",
            f"Sender: {str(email.get('name') or '').strip()} {str(email.get('address') or '').strip()}" if isinstance(email, dict) else "",
            f"Route: {category}",
        )
        if part.strip()
    )


def _triage_signals(message: dict[str, Any]) -> dict[str, Any]:
    message_id = str(message.get("id") or "").strip()
    if not message_id:
        return {}
    try:
        from vergil import statement_replies

        state = statement_replies.message_reply(hashlib.sha1(message_id.encode("utf-8")).hexdigest()[:16])
    except Exception:
        return {}
    return {"statement_reply": state} if state else {}


def build_email_filename(
    seq: int,
    message: dict[str, Any],
    matter: MatterTarget,
    category: str,
    *,
    include_thread_context: bool = False,
    signals: dict[str, Any] | None = None,
) -> str:
    direction = billing_ledger.direction_from_sender(message)
    description = email_pdf_label.describe_email(
        message, category=category, direction=direction, client_name=matter.canonical_name,
        signals=signals if signals is not None else _triage_signals(message),
    )
    return f"{seq}[{direction}]" + safe_filename(f"{description}-{surname_label(matter.canonical_name).upper()}.pdf")


def invoice_fee_note_text(message: dict[str, Any]) -> str:
    return " ".join(
        [
            str(message.get("subject") or ""),
            str(message.get("bodyPreview") or ""),
            recipients_blob([message.get("from") or {}, message.get("sender") or {}]),
        ]
    )


def is_invoice_fee_note_message(message: dict[str, Any]) -> bool:
    return bool(INVOICE_FEE_NOTE_RE.search(invoice_fee_note_text(message)))


def is_invoice_fee_note_attachment(attachment: dict[str, Any]) -> bool:
    return bool(INVOICE_FEE_NOTE_RE.search(str(attachment.get("name") or "")))


def filter_invoice_fee_note_attachments(attachments: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [dict(row) for row in attachments if is_invoice_fee_note_attachment(row)]


def is_process_server_invoice_message(message: dict[str, Any]) -> bool:
    subject = str(message.get("subject") or "")
    if not PROCESS_SERVER_INVOICE_SUBJECT_RE.search(subject):
        return False
    sender_blob = recipients_blob([message.get("from") or {}, message.get("sender") or {}])
    return not sender_blob or bool(PROCESS_SERVER_SENDER_RE.search(sender_blob) or "example process servers ltd" in subject.lower())


def is_pdf_attachment(attachment: dict[str, Any]) -> bool:
    name = str(attachment.get("name") or "").lower()
    content_type = str(attachment.get("content_type") or attachment.get("contentType") or "").lower()
    return name.endswith(".pdf") or content_type == "application/pdf"


def attachment_bytes(attachment: dict[str, Any]) -> bytes:
    try:
        return base64.b64decode(str(attachment.get("content_bytes") or attachment.get("contentBytes") or ""), validate=True)
    except Exception:
        return b""


def extract_pdf_attachment_text(attachment: dict[str, Any]) -> str:
    cached = attachment.get("_pdf_text")
    if isinstance(cached, str):
        return cached
    if not is_pdf_attachment(attachment):
        return ""
    raw = attachment_bytes(attachment)
    if not raw:
        return ""
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw))
        parts: list[str] = []
        for page in reader.pages[:8]:
            try:
                parts.append(page.extract_text() or "")
            except Exception:
                continue
        text = "\n".join(parts)
    except Exception:
        text = ""
    attachment["_pdf_text"] = text
    return text


def clean_process_server_client_name(value: str) -> str:
    text = PROCESS_SERVER_CLIENT_STOP_RE.sub("", str(value or ""))
    text = re.sub(r"^[\s:.\-|]*(?:name\b)?[\s:.\-|]*", "", text, flags=re.IGNORECASE)
    text = normalise_text(text).strip(" .:-|")
    if not text:
        return ""
    match = PERSON_NAME_RE.search(text)
    if not match:
        return ""
    name = normalise_text(match.group(0))
    key = normalise_key(name)
    if len(key.split()) < 2:
        return ""
    if any(token in key for token in ("example process", "example family law", "solicitor", "invoice", "support ltd")):
        return ""
    return name


def extract_process_server_invoice_client_name(text: str) -> str:
    lines = [line.strip(" \t:.-|") for line in str(text or "").replace("\r", "\n").split("\n")]
    lines = [line for line in lines if line]
    for index, line in enumerate(lines):
        match = PROCESS_SERVER_CLIENT_LABEL_RE.search(line)
        if not match:
            continue
        candidate = clean_process_server_client_name(match.group("value"))
        if candidate:
            return candidate
        for follow in lines[index + 1 : index + 4]:
            candidate = clean_process_server_client_name(follow)
            if candidate:
                return candidate
    compact = "\n".join(lines)
    fallback = re.search(
        r"\bclient\s+name\b\s*[:\-\n ]+\s*(?P<name>[A-Z][A-Za-z'`-]+(?:\s+[A-Z][A-Za-z'`-]+){1,5})\b",
        compact,
        re.IGNORECASE,
    )
    return clean_process_server_client_name(fallback.group("name")) if fallback else ""


def process_server_invoice_client_names(attachments: Sequence[dict[str, Any]]) -> list[str]:
    names: dict[str, str] = {}
    for attachment in attachments:
        if not isinstance(attachment, dict) or not is_pdf_attachment(attachment):
            continue
        text = extract_pdf_attachment_text(attachment)
        lines = [line.strip(" \t:.-|") for line in str(text or "").replace("\r", "\n").split("\n")]
        for line in lines:
            label = PROCESS_SERVER_CLIENT_LABEL_RE.search(line)
            candidate = clean_process_server_client_name(label.group("value")) if label else ""
            if candidate:
                names.setdefault(normalise_key(candidate), candidate)
    return list(names.values())


def extract_process_server_invoice_client_from_attachments(attachments: Sequence[dict[str, Any]]) -> str:
    for attachment in attachments:
        if not isinstance(attachment, dict) or not is_pdf_attachment(attachment):
            continue
        client_name = extract_process_server_invoice_client_name(extract_pdf_attachment_text(attachment))
        if client_name:
            return client_name
    return ""


def match_process_server_invoice_attachment_to_matter(
    message: dict[str, Any],
    attachments: Sequence[dict[str, Any]],
    matters: Sequence[MatterTarget],
) -> MatchResult:
    if not is_process_server_invoice_message(message):
        return MatchResult(None, "not_process_server_invoice", 0)
    if not attachments:
        return MatchResult(None, "process_server_invoice_no_attachments", 0)
    names = process_server_invoice_client_names(attachments)
    if len(names) > 1:
        return MatchResult(None, "process_server_invoice_multi_client", 0, detail=f"The invoice names {len(names)} clients.")
    client_name = extract_process_server_invoice_client_from_attachments(attachments)
    if not client_name:
        return MatchResult(None, "process_server_invoice_client_not_found", 0)
    probe = dict(message)
    probe["bodyPreview"] = normalise_text(f"{message.get('bodyPreview') or ''} Client Name: {client_name}")
    match = match_message_to_matter(probe, matters)
    if match.matter is None:
        return MatchResult(None, f"process_server_invoice_client_{match.reason}", match.score)
    return MatchResult(match.matter, f"process_server_invoice_client,{match.reason}", match.score)


def filter_invoice_fee_note_attachments_for_message(
    message: dict[str, Any],
    attachments: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    selected = filter_invoice_fee_note_attachments(attachments)
    if not is_process_server_invoice_message(message):
        return selected
    selected_names = {str(row.get("name") or "") for row in selected}
    for attachment in attachments:
        if str(attachment.get("name") or "") in selected_names or not is_pdf_attachment(attachment):
            continue
        if extract_process_server_invoice_client_name(extract_pdf_attachment_text(attachment)):
            selected.append(dict(attachment))
            selected_names.add(str(attachment.get("name") or ""))
    return selected


def invoice_fee_note_billing_details(
    message: dict[str, Any],
    attachments: Sequence[dict[str, Any]] = (),
) -> dict[str, str]:
    text = " ".join(
        [
            invoice_fee_note_text(message),
            " ".join(str(row.get("name") or "") for row in attachments),
        ]
    )
    amount = ""
    match = AMOUNT_RE.search(text)
    if match:
        amount = normalise_text(match.group(0))
    date_value = ""
    explicit_date = DATE_RE.search(text)
    if explicit_date:
        date_value = normalise_text(explicit_date.group(0))
    else:
        date_value = str(message.get("receivedDateTime") or message.get("sentDateTime") or "")[:10]
    sender = message.get("from") or message.get("sender") or {}
    email = sender.get("emailAddress") if isinstance(sender, dict) else {}
    payee = normalise_text(str((email or {}).get("name") or (email or {}).get("address") or ""))
    return {
        "amount": amount,
        "date": date_value,
        "payee": payee,
        "review": "" if amount and date_value and payee else "billing details need review",
    }


def format_billing_details(details: dict[str, str]) -> str:
    bits = []
    for key in ("amount", "date", "payee"):
        value = normalise_text(str(details.get(key) or ""))
        if value:
            bits.append(f"{key}={value}")
    review = normalise_text(str(details.get("review") or ""))
    if review:
        bits.append(review)
    return "; ".join(bits) if bits else "billing details need review"


def folder_query(
    client: GraphClient,
    folder_name: str,
    order_by: str,
    filter_expr: str,
    top: int,
) -> list[dict[str, Any]]:
    limit = max(1, int(top or 50))
    page_size = min(limit, 100)
    params = {
        "$top": str(page_size),
        "$orderby": order_by,
        "$select": (
            "id,subject,receivedDateTime,sentDateTime,from,sender,toRecipients,ccRecipients,"
            "hasAttachments,categories,internetMessageId,conversationId,webLink,bodyPreview"
        ),
        "$filter": filter_expr,
    }
    path = client.mailbox_path(f"/mailFolders/{urllib.parse.quote(folder_name, safe='')}/messages")
    rows: list[dict[str, Any]] = []
    next_url = ""
    while len(rows) < limit:
        payload = client.graph("GET", next_url or path, params=None if next_url else params)
        for row in payload.get("value", []) or []:
            if isinstance(row, dict):
                rows.append(row)
                if len(rows) >= limit:
                    break
        next_url = str(payload.get("@odata.nextLink") or "").strip()
        if not next_url:
            break
    return rows


def collect_messages(client: GraphClient, since_iso: str, top: int, message_id: str = "") -> list[dict[str, Any]]:
    if message_id:
        row = client.graph(
            "GET",
            client.mailbox_path(f"/messages/{urllib.parse.quote(message_id, safe='')}"),
            params={
                "$select": (
                    "id,subject,receivedDateTime,sentDateTime,from,sender,toRecipients,ccRecipients,"
                    "hasAttachments,categories,internetMessageId,conversationId,webLink,bodyPreview,parentFolderId"
                )
            },
        )
        return [row] if isinstance(row, dict) else []
    rows: list[dict[str, Any]] = []
    for row in folder_query(client, "inbox", "receivedDateTime desc", f"receivedDateTime ge {since_iso}", top):
        copy = dict(row)
        copy["_direction"] = "in"
        rows.append(copy)
    for row in folder_query(client, "sentitems", "sentDateTime desc", f"sentDateTime ge {since_iso}", top):
        copy = dict(row)
        copy["_direction"] = "out"
        rows.append(copy)
    by_id = {str(row.get("id") or ""): row for row in rows if str(row.get("id") or "")}
    return sorted(by_id.values(), key=lambda row: str(row.get("receivedDateTime") or row.get("sentDateTime") or ""))


def fetch_file_attachments(client: GraphClient, message_id: str) -> list[dict[str, Any]]:
    quoted = urllib.parse.quote(message_id, safe="")
    payload = client.graph("GET", client.mailbox_path(f"/messages/{quoted}/attachments"))
    attachments: list[dict[str, Any]] = []
    for row in payload.get("value", []) or []:
        if not isinstance(row, dict) or bool(row.get("isInline")):
            continue
        attachment_id = str(row.get("id") or "").strip()
        if not attachment_id:
            continue
        detail = client.graph(
            "GET",
            client.mailbox_path(f"/messages/{quoted}/attachments/{urllib.parse.quote(attachment_id, safe='')}"),
        )
        if "fileAttachment" not in str(detail.get("@odata.type") or ""):
            continue
        content = str(detail.get("contentBytes") or "").strip()
        if not content:
            continue
        attachments.append(
            {
                "name": safe_filename(str(detail.get("name") or "attachment")),
                "content_bytes": content,
                "content_type": str(detail.get("contentType") or ""),
                "content_id": str(detail.get("contentId") or ""),
                "size": int(detail.get("size") or 0),
            }
        )
    return attachments


def court_attachment_decision(
    client: GraphClient, message: dict[str, Any], attachments: list[dict[str, Any]], category: str, matter_id: str
) -> dict[int, dict[str, Any]]:
    if category != "Court" or not attachments or is_sent_message(message):
        return {}
    decision = court_attachment_rules.decide_for_message(client, message, attachments, matter_id=str(matter_id or ""))
    rows = {int(row["index"]): row for row in decision["attachments"]}
    for row in rows.values():
        row["rejection_reason"] = decision["rejection_reason"]
    return rows


def _attachment_notes(decisions: dict[int, dict[str, Any]]) -> tuple[list[dict[str, str]], str]:
    listed = [
        {"name": str(row["name"]), "action": str(row["action"]), "reason": str(row.get("flag") or row["reason"])}
        for row in decisions.values()
        if row["action"] == court_attachment_rules.SKIP or row.get("flag")
    ]
    rejection = next((str(row.get("rejection_reason") or "") for row in decisions.values() if row.get("rejection_reason")), "")
    bits = ([f"court_rejection={rejection}"] if rejection else []) + [f"{item['action']}:{item['reason']}" for item in listed]
    return listed, "; ".join(bits)


def destination_exists(destination: str, access_token: str) -> bool:
    try:
        graph_files.metadata(destination, access_token=access_token)
        return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise


def allocate_destination(destination: str, access_token: str) -> str:
    path = normalise_graph_path(destination)
    if not destination_exists(path, access_token):
        return path
    parent, _, name = path.rpartition("/")
    stem, dot, suffix = name.rpartition(".")
    if not dot:
        stem, suffix = name, ""
    else:
        suffix = "." + suffix
    for number in range(2, 1000):
        candidate = f"{parent}/{stem} ({number}){suffix}" if parent else f"{stem} ({number}){suffix}"
        if not destination_exists(candidate, access_token):
            return candidate
    raise RuntimeError(f"Could not allocate unique OneDrive destination for {destination}")


def identical_file_already_saved(destination: str, size: int, access_token: str) -> bool:
    try:
        item = graph_files.metadata(destination, access_token=access_token)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise
    except Exception as exc:
        text = str(exc).lower()
        if "404" in text or "notfound" in text or "itemnotfound" in text:
            return False
        raise
    remote_size = item.get("size") if isinstance(item, dict) else None
    return isinstance(remote_size, int) and not isinstance(remote_size, bool) and remote_size == size


PDF_FILED = "pdf_filed"
_PDF_FILED_FIELDS = ("id", "name", "webUrl", "parentReference", "destination", "_destination")


def _still_in_folder(filed: str, pdf_destination: str, files_token: str) -> bool:
    folder = normalise_graph_path(pdf_destination).rpartition("/")[0]
    if not filed or normalise_graph_path(filed).rpartition("/")[0].lower() != folder.lower():
        return False
    return graph_path_exists(filed, files_token)


def file_email_pdf(
    state: dict[str, Any], key: str, message_id: str, local_pdf: Path, pdf_destination: str, matter_id: str, files_token: str, no_write: bool
) -> dict[str, Any]:
    print_message_pdf(message_id, local_pdf, matter_id, no_write, skip_permission_check=True)
    earlier = None if no_write else (state.get(PDF_FILED) or {}).get(key)
    if isinstance(earlier, dict) and _still_in_folder(str(earlier.get("_destination") or ""), pdf_destination, files_token):
        return {**earlier, "reused": True}
    upload_result = upload_local_file(local_pdf, pdf_destination, files_token, no_write)
    if not no_write:
        state.setdefault(PDF_FILED, {})[key] = {k: upload_result[k] for k in _PDF_FILED_FIELDS if upload_result.get(k) is not None}
        write_state(state, STATE_PATH)
    return upload_result


def mark_processed(state: dict[str, Any], key: str, row: dict[str, Any]) -> None:
    state.setdefault("processed", {})[key] = row
    (state.get(PDF_FILED) or {}).pop(key, None)


def upload_local_file(
    local_path: Path, destination: str, access_token: str, dry_run: bool, *, skip_identical: bool = False
) -> dict[str, Any]:
    if skip_identical:
        path = normalise_graph_path(destination)
        if identical_file_already_saved(path, local_path.stat().st_size, access_token):
            return {"skipped": "already_saved", "destination": path, "_destination": path, "dry_run": dry_run}
    final_destination = allocate_destination(destination, access_token) if not dry_run else normalise_graph_path(destination)
    if dry_run:
        return {"dry_run": True, "destination": final_destination, "bytes": local_path.stat().st_size if local_path.exists() else 0}
    result = graph_files.upload(local_path, final_destination, access_token=access_token, conflict_behavior="fail")
    result["_destination"] = final_destination
    return result


def live_folder_index(target_folder: str, access_token: str, *, dry_run: bool) -> list[dict[str, Any]]:
    if dry_run:
        return []
    payload = graph_files.list_children(target_folder, access_token=access_token)
    folder = normalise_graph_path(target_folder)
    rows: list[dict[str, Any]] = []
    for item in payload.get("value", []) or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        rows.append(
            {
                "type": "folder" if "folder" in item else "file",
                "name": name,
                "path": f"{folder}/{name}",
            }
        )
    return rows


def graph_path_exists(path: str, access_token: str) -> bool:
    try:
        graph_files.metadata(path, access_token=access_token)
        return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise
    except Exception as exc:
        text = str(exc).lower()
        if "404" in text or "notfound" in text or "itemnotfound" in text:
            return False
        raise


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def append_csv(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "event_utc",
        "matter_id",
        "client_name",
        "direction",
        "category",
        "message_key_hash",
        "subject",
        "received_utc",
        "sent_utc",
        "pdf_destination",
        "attachment_destinations",
        "document_mode",
        "billing_details",
        "status",
        "notes",
    ]
    exists = path.exists()
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv_safe.dict_writer(handle, fieldnames)
        if not exists:
            writer.writeheader()
        writer.writerow({name: payload.get(name, "") for name in fieldnames})


def load_register_rows(path: Path = REGISTER_CSV) -> list[dict[str, str]]:
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            return [row for row in csv.DictReader(handle)]
    except Exception:
        return []


def _message_hidden_archive_state(message: dict[str, Any]) -> dict[str, Any]:
    direct = message.get("_hidden_state")
    if isinstance(direct, dict):
        return direct
    for row in message.get("singleValueExtendedProperties") or []:
        if not isinstance(row, dict):
            continue
        raw = str(row.get("value") or "").strip()
        if not raw or "email-print-archive" not in raw and "caseforge.email-print-archive" not in raw:
            continue
        try:
            parsed = json.loads(raw)
        except Exception:
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


def archive_skip_reason(
    message: dict[str, Any],
    processed_state: dict[str, Any],
    register_rows: Sequence[dict[str, Any]],
) -> str:
    key = hash_value(message_identity(message))
    recorded = (processed_state.get("processed") or {}).get(key) if key else None
    if recorded is not None and not _is_dry_run_record(recorded):
        return "already_processed_state"
    hidden = _message_hidden_archive_state(message)
    if key and str(hidden.get("message_key_hash") or "") == key:
        return "already_processed_hidden_state"
    if key and any(str(row.get("message_key_hash") or "") == key and not _is_dry_run_record(row) for row in register_rows):
        return "already_processed_register"
    return ""


def _is_dry_run_record(record: Any) -> bool:
    return isinstance(record, dict) and str(record.get("status") or "") == "dry_run"


def destination_in_index(destination: str, index_items: Sequence[dict[str, Any]]) -> bool:
    wanted = normalise_graph_path(destination).lower()
    if not wanted:
        return False
    for row in index_items:
        if row.get("type") != "file":
            continue
        if normalise_graph_path(str(row.get("path") or "")).lower() == wanted:
            return True
    return False


def read_state(path: Path = STATE_PATH) -> dict[str, Any]:
    if not path.exists():
        return {"processed": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"processed": {}}
    if not isinstance(data, dict):
        return {"processed": {}}
    data.setdefault("processed", {})
    return data


def write_state(payload: dict[str, Any], path: Path = STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    from atomic_json import atomic_write_json
    atomic_write_json(path, payload)


def build_print_command(message_id: str, output_pdf: Path, matter_id: str, *, skip_permission_check: bool = False) -> list[str]:
    command = [
        sys.executable,
        str(PRINT_SCRIPT),
        "--message-id",
        message_id,
        "--output",
        str(output_pdf),
    ]
    if skip_permission_check:
        command.append("--skip-permission-check")
    else:
        command.extend(["--matter-id", matter_id])
    return command


def print_message_pdf(
    message_id: str,
    output_pdf: Path,
    matter_id: str,
    dry_run: bool,
    *,
    skip_permission_check: bool = False,
) -> None:
    if dry_run:
        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        output_pdf.write_bytes(b"%PDF-1.4\n% dry run placeholder\n")
        return
    subprocess.run(
        build_print_command(message_id, output_pdf, matter_id, skip_permission_check=skip_permission_check),
        check=True,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=900,
    )


def process_messages(
    *,
    client: GraphClient,
    files_token: str,
    matters: Sequence[MatterTarget],
    messages: Sequence[dict[str, Any]],
    index_items: Sequence[dict[str, Any]],
    dry_run: bool,
    max_messages: int,
    document_mode: str = "",
) -> dict[str, Any]:
    state = read_state(STATE_PATH)
    processed = state.setdefault("processed", {})
    register_rows = load_register_rows(REGISTER_CSV)
    allocated_sequences: dict[str, int] = {}
    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    tmp_dir = TMP_ROOT / run_id
    mode = normalise_key(document_mode)
    invoice_fee_note_mode = mode in {"invoice fee note", "invoice fee notes", "invoices fee notes"}
    mode_label = "invoice_fee_note" if invoice_fee_note_mode else "standard"
    results: dict[str, Any] = {
        "processed": [],
        "skipped": [],
        "errors": [],
        "register_csv": str(REGISTER_CSV),
        "document_mode": mode_label,
    }
    handled = 0
    try:
        for message_index, message in enumerate(messages):
            if handled >= max_messages:
                break
            message_id = str(message.get("id") or "").strip()
            key = hash_value(message_identity(message))
            if not message_id or not key:
                continue
            skip_reason = archive_skip_reason(message, state, register_rows)
            if skip_reason:
                results["skipped"].append({"message_key_hash": key, "reason": skip_reason})
                continue
            no_file = no_file_reason(message)
            if no_file:
                hidden = mark_message_no_file(client, message, key=key, reason=no_file, dry_run=dry_run)
                processed[key] = hidden
                results["skipped"].append({"message_key_hash": key, "reason": f"dealt_no_file:{no_file}"})
                handled += 1
                continue
            attachments: list[dict[str, Any]] = []
            attachments_loaded = False
            match = match_message_to_matter(message, matters)
            if match.matter is None:
                adjacent_match = match_ccms_confirmation_from_adjacent_laa(message, messages, matters, message_index)
                if adjacent_match.reason not in {
                    "not_ccms_submission_confirmation",
                    "ccms_adjacent_laa_no_timestamp",
                    "ccms_adjacent_laa_unmatched",
                }:
                    match = adjacent_match
            if match.matter is None and invoice_fee_note_mode and is_process_server_invoice_message(message):
                if bool(message.get("hasAttachments")):
                    attachments = fetch_file_attachments(client, message_id)
                    attachments_loaded = True
                express_match = match_process_server_invoice_attachment_to_matter(message, attachments, matters)
                if express_match.reason != "not_process_server_invoice":
                    match = express_match
            if match.matter is None:
                results["skipped"].append(
                    {
                        "message_key_hash": key,
                        "subject": str(message.get("subject") or ""),
                        "reason": match.reason,
                        "score": match.score,
                        **({"detail": match.detail} if match.detail else {}),
                    }
                )
                continue
            matter = match.matter
            category = classify_message_category(message)
            matter_path = resolve_matter_folder(matter, index_items)
            if not matter_path:
                results["errors"].append({"message_key_hash": key, "client": matter.canonical_name, "error": "matter_folder_not_found"})
                continue
            billing_details = {}
            if invoice_fee_note_mode:
                if bool(message.get("hasAttachments")):
                    if not attachments_loaded:
                        attachments = fetch_file_attachments(client, message_id)
                        attachments_loaded = True
                matching_attachments = filter_invoice_fee_note_attachments_for_message(message, attachments)
                if not is_invoice_fee_note_message(message) and not matching_attachments:
                    results["skipped"].append({"message_key_hash": key, "reason": "invoice_fee_note_no_match"})
                    continue
                attachment_target_folder = choose_invoice_fee_note_folder(matter_path, matter, index_items)
                if not attachment_target_folder:
                    results["errors"].append(
                        {
                            "message_key_hash": key,
                            "client": matter.canonical_name,
                            "error": "invoice_fee_notes_folder_not_found",
                        }
                    )
                    continue
                target_folder = choose_correspondence_folder(matter_path, category, index_items)
                attachments = matching_attachments
                billing_details = invoice_fee_note_billing_details(message, attachments)
            else:
                target_folder = choose_correspondence_folder(matter_path, category, index_items)
            if category == "Others":
                others = ensure_others_target_folder(matter, matter_path, target_folder, index_items, files_token, dry_run=dry_run)
                if others["action"] == "held_billed":
                    results["skipped"].append(
                        {"message_key_hash": key, "subject": str(message.get("subject") or ""), "reason": "billed_matter_held", "detail": others["why"]}
                    )
                    continue
                if others["action"] in {"created", "would_create"}:
                    results.setdefault("created_folders", []).append(others)
            seq = next_sequence_number(target_folder, index_items, allocated_sequences)
            filename = build_email_filename(seq, message, matter, category)
            from onboarding.pipeline import billed as billed_rule

            post_bill = billed_rule.is_billed(matter.matter_id, matter_path, target_folder)[0]
            if post_bill:
                filename = billed_rule.post_bill_name(filename)
            local_pdf = tmp_dir / matter.matter_id / filename
            pdf_destination = f"{target_folder}/{filename}"
            if destination_in_index(pdf_destination, index_items):
                results["skipped"].append({"message_key_hash": key, "reason": "already_saved_onedrive_index", "destination": pdf_destination})
                continue
            try:
                upload_result = file_email_pdf(state, key, message_id, local_pdf, pdf_destination, matter.matter_id, files_token, dry_run)
                attachment_destinations: list[str] = []
                attachments_already_saved: list[dict[str, str]] = []
                ours = is_sent_message(message)
                skip_attachments = ours or is_delivery_failure(message_routing_meta(message))
                own_not_saved = own_attachments_not_saved(client, message) if ours else []
                if skip_attachments:
                    attachments = []
                    attachments_loaded = True
                if not attachments_loaded:
                    attachments = fetch_file_attachments(client, message_id) if bool(message.get("hasAttachments")) else []
                court_decisions = {} if invoice_fee_note_mode else attachment_duplicate_guard.apply(
                    court_attachment_decision(client, message, attachments, category, matter.matter_id), attachments, matter.matter_id, category=category
                )
                attachments_not_saved, attachment_note = _attachment_notes(court_decisions)
                if own_not_saved:
                    attachments_not_saved, attachment_note = own_not_saved, f"skip:{OUR_OWN_ATTACHMENT} x{len(own_not_saved)}"
                for attachment_index, attachment in enumerate(attachments, start=1):
                    attachment_name = safe_filename(str(attachment.get("name") or "attachment"))
                    if court_decisions.get(attachment_index, {}).get("action") == court_attachment_rules.SKIP:
                        continue
                    if invoice_fee_note_mode and category != "Client":
                        attachment_folder = choose_invoice_fee_note_folder(matter_path, matter, index_items)
                        attachment_reason = "invoice_fee_note_attachment"
                    else:
                        attachment_folder, attachment_reason = attachment_archive_target(
                            message=message,
                            attachment=attachment,
                            matter=matter,
                            matter_path=matter_path,
                            category=category,
                            index_items=index_items,
                            email_folder=target_folder,
                        )
                    if not attachment_folder:
                        results["errors"].append(
                            {
                                "message_key_hash": key,
                                "client": matter.canonical_name,
                                "attachment": attachment_name,
                                "error": f"attachment_target_not_found:{attachment_reason}",
                            }
                        )
                        continue
                    local_attachment = local_pdf.parent / f"attachment-{attachment_index}-{attachment_name}"
                    local_attachment.parent.mkdir(parents=True, exist_ok=True)
                    local_attachment.write_bytes(base64.b64decode(str(attachment.get("content_bytes") or "").encode("ascii")))
                    attachment_destination = f"{attachment_folder}/{billed_rule.post_bill_name(attachment_name) if post_bill else attachment_name}"
                    attachment_result = upload_local_file(local_attachment, attachment_destination, files_token, dry_run, skip_identical=True)
                    if attachment_result.get("skipped"):
                        attachments_already_saved.append({"name": attachment_name, "destination": str(attachment_result.get("destination") or ""), "skipped": str(attachment_result["skipped"])})
                    attachment_destinations.append(str(attachment_result.get("_destination") or attachment_result.get("destination") or attachment_destination))
                    if not dry_run:
                        attachment_duplicate_guard.record_filed(matter.matter_id, attachment, attachment_destinations[-1])
                if not dry_run:
                    set_message_hidden_state(
                        client,
                        message_id,
                        "email-print-archive",
                        {
                            "schema": "caseforge.email-print-archive.v1",
                            "saved_by": saved_by_label(),
                            "message_key_hash": key,
                            "matter_id": matter.matter_id,
                            "document_mode": mode_label,
                            "pdf_destination": str(upload_result.get("_destination") or pdf_destination),
                            "attachment_destinations": attachment_destinations,
                            "updated_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                        },
                    )
                row = {
                    "event_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                    "saved_by": saved_by_label(),
                    "matter_id": matter.matter_id,
                    "client_name": matter.canonical_name,
                    "direction": str(message.get("_direction") or ""),
                    "category": category,
                    "message_key_hash": key,
                    "subject": str(message.get("subject") or ""),
                    "received_utc": str(message.get("receivedDateTime") or ""),
                    "sent_utc": str(message.get("sentDateTime") or ""),
                    "pdf_destination": str(upload_result.get("_destination") or upload_result.get("destination") or pdf_destination),
                    "attachment_destinations": "; ".join(attachment_destinations),
                    "document_mode": mode_label,
                    "billing_details": format_billing_details(billing_details) if invoice_fee_note_mode else "",
                    "status": "dry_run" if dry_run else "printed",
                    "rule": message_rule_id(message),
                    "notes": f"match={match.reason}; score={match.score}; rule={message_rule_id(message)}" + (f"; {attachment_note}" if attachment_note else "") + (f"; skip:already_saved x{len(attachments_already_saved)}" if attachments_already_saved else ""),
                }
                if not dry_run:
                    append_jsonl(REGISTER_JSONL, row)
                    append_csv(REGISTER_CSV, row)
                    mark_processed(state, key, row)
                results["processed"].append(row)
                if attachments_not_saved:
                    results.setdefault("attachments_not_saved", []).append({"message_key_hash": key, "attachments": attachments_not_saved})
                if attachments_already_saved:
                    results.setdefault("attachments_already_saved", []).append({"message_key_hash": key, "attachments": attachments_already_saved})
                handled += 1
            except Exception as exc:
                results["errors"].append({
                    "message_key_hash": key, "client": matter.canonical_name, "subject": str(message.get("subject") or ""), "error": str(exc),
                    "transient": _is_transient_job_failure(exc), "error_type": type(exc).__name__,
                })
        if not dry_run:
            state["updated_utc"] = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
            write_state(state, STATE_PATH)
    finally:
        if tmp_dir.exists() and not dry_run:
            shutil.rmtree(tmp_dir)
    return results


def process_explicit_target_message(
    *,
    client: GraphClient,
    files_token: str,
    message: dict[str, Any],
    target: dict[str, Any],
    dry_run: bool,
    document_mode: str = "",
    held: bool = False,
) -> dict[str, Any]:
    message_id = str(message.get("id") or "").strip()
    if not message_id:
        raise RuntimeError("Explicit email print target is missing a message id.")
    no_write = bool(dry_run or held)
    if not message.get("_direction") and is_firm_sent(message, sent_items_folder_id(client)):
        message = {**message, "_direction": "out"}
    root_path = normalise_graph_path(str(target.get("root_path") or ""))
    target_folder = normalise_graph_path(str(target.get("target_folder") or ""))
    if not root_path or not target_folder:
        raise RuntimeError("Explicit email print target is missing root_path or target_folder.")
    if target_folder != root_path and not target_folder.startswith(f"{root_path}/"):
        raise RuntimeError("Explicit email print target folder is not below the target root.")

    client_name = normalise_text(str(target.get("client_name") or "Email Print Client"))
    matter_id = str(target.get("matter_id") or f"folder:{hash_value(root_path)[:16]}")
    category = normalise_text(str(target.get("file_category") or target.get("category") or classify_message_category(message)))
    matter = MatterTarget(matter_id=matter_id, canonical_name=client_name, live_matter_folder=root_path)
    mode = normalise_key(document_mode)
    invoice_fee_note_mode = mode in {"invoice fee note", "invoice fee notes", "invoices fee notes"}
    mode_label = "explicit-target-invoice_fee_note" if invoice_fee_note_mode else "explicit-target"

    state = read_state(STATE_PATH)
    state.setdefault("processed", {})
    register_rows = load_register_rows(REGISTER_CSV)
    key = hash_value(message_identity(message))
    skip_reason = archive_skip_reason(message, state, register_rows)
    if skip_reason:
        return {
            "processed": [],
            "skipped": [{"message_key_hash": key, "reason": skip_reason, "mode": mode_label}],
            "errors": [],
            "register_csv": str(REGISTER_CSV),
            "mode": mode_label,
        }

    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    tmp_dir = TMP_ROOT / run_id / matter_id.replace(":", "-")
    local_pdf = tmp_dir / "email.pdf"
    result: dict[str, Any] = {"processed": [], "skipped": [], "errors": [], "register_csv": str(REGISTER_CSV), "mode": mode_label}
    if category == "Others" and target_folder.rpartition("/")[0] == root_path and target_folder.rpartition("/")[2].startswith("Correspondence-with-Others"):
        others = ensure_others_target_folder(matter, root_path, target_folder, [], files_token, dry_run=no_write)
        if others["action"] == "held_billed":
            result["skipped"].append({"message_key_hash": key, "reason": "billed_matter_held", "detail": others["why"], "mode": mode_label})
            return result
        if others["action"] in {"created", "would_create"}:
            result.setdefault("created_folders", []).append(others)
    try:
        folder_items = live_folder_index(target_folder, files_token, dry_run=dry_run)
        root_items = live_folder_index(root_path, files_token, dry_run=dry_run)
        seq = next_sequence_number(target_folder, folder_items, {})
        filename = build_email_filename(seq, message, matter, category, include_thread_context=True)
        local_pdf = tmp_dir / filename
        pdf_destination = f"{target_folder}/{filename}"
        upload_result = file_email_pdf(state, key, message_id, local_pdf, pdf_destination, matter_id, files_token, no_write)

        attachment_destinations: list[str] = []
        attachments_already_saved: list[dict[str, str]] = []
        filed_locals: list[Path] = [local_pdf]
        ours = is_sent_message(message)
        skip_attachments = ours or is_delivery_failure(message_routing_meta(message))
        attachments = [] if skip_attachments else (fetch_file_attachments(client, message_id) if bool(message.get("hasAttachments")) else [])
        own_not_saved = own_attachments_not_saved(client, message) if ours else []
        invoice_attachment_names: set[str] = set()
        invoice_attachment_folder = ""
        if invoice_fee_note_mode:
            matching_attachments = filter_invoice_fee_note_attachments_for_message(message, attachments)
            invoice_attachment_names = {str(row.get("name") or "") for row in matching_attachments}
            if matching_attachments and category != "Client":
                invoice_attachment_folder = choose_invoice_fee_note_folder(root_path, matter, root_items)
                if not invoice_attachment_folder:
                    invoice_attachment_folder = invoice_fee_note_folder(root_path, client_name)
            elif is_invoice_fee_note_message(message):
                result["errors"].append(
                    {
                        "message_key_hash": key,
                        "client": client_name,
                        "error": "invoice_fee_note_attachment_not_found",
                    }
                )
        court_decisions = {} if invoice_fee_note_mode else attachment_duplicate_guard.apply(
            court_attachment_decision(client, message, attachments, category, matter_id), attachments, matter_id, category=category
        )
        attachments_not_saved, attachment_note = _attachment_notes(court_decisions)
        if own_not_saved:
            attachments_not_saved, attachment_note = own_not_saved, f"skip:{OUR_OWN_ATTACHMENT} x{len(own_not_saved)}"
        if attachments_not_saved:
            result["attachments_not_saved"] = [{"message_key_hash": key, "attachments": attachments_not_saved}]
        for attachment_index, attachment in enumerate(attachments, start=1):
            attachment_name = safe_filename(str(attachment.get("name") or "attachment"))
            if court_decisions.get(attachment_index, {}).get("action") == court_attachment_rules.SKIP:
                continue
            if invoice_fee_note_mode:
                if attachment_name not in invoice_attachment_names:
                    continue
                attachment_folder = invoice_attachment_folder
                attachment_reason = "invoice_fee_note_attachment"
            else:
                attachment_folder, attachment_reason = attachment_archive_target(
                    message=message,
                    attachment=attachment,
                    matter=matter,
                    matter_path=root_path,
                    category=category,
                    index_items=root_items,
                    email_folder=target_folder,
                )
            if not attachment_folder:
                result["errors"].append(
                    {
                        "message_key_hash": key,
                        "client": client_name,
                        "attachment": attachment_name,
                        "error": f"attachment_target_not_found:{attachment_reason}",
                    }
                )
                continue
            local_attachment = local_pdf.parent / f"attachment-{attachment_index}-{attachment_name}"
            local_attachment.parent.mkdir(parents=True, exist_ok=True)
            local_attachment.write_bytes(base64.b64decode(str(attachment.get("content_bytes") or "").encode("ascii")))
            filed_locals.append(local_attachment)
            attachment_destination = f"{attachment_folder}/{attachment_name}"
            attachment_result = upload_local_file(local_attachment, attachment_destination, files_token, no_write, skip_identical=True)
            if attachment_result.get("skipped"):
                attachments_already_saved.append({"name": attachment_name, "destination": str(attachment_result.get("destination") or ""), "skipped": str(attachment_result["skipped"])})
            attachment_destinations.append(str(attachment_result.get("_destination") or attachment_result.get("destination") or attachment_destination))
            if not no_write:
                attachment_duplicate_guard.record_filed(matter_id, attachment, attachment_destinations[-1])

        if not no_write:
            set_message_hidden_state(
                client,
                message_id,
                "email-print-archive",
                {
                    "schema": "caseforge.email-print-archive.v1",
                    "saved_by": saved_by_label(),
                    "message_key_hash": key,
                    "matter_id": matter_id,
                    "pdf_destination": str(upload_result.get("_destination") or pdf_destination),
                    "attachment_destinations": attachment_destinations,
                    "mode": mode_label,
                    "updated_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                },
            )

        if attachments_already_saved:
            result["attachments_already_saved"] = [{"message_key_hash": key, "attachments": attachments_already_saved}]

        row = {
            "event_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
            "saved_by": saved_by_label(),
            "matter_id": matter_id,
            "client_name": client_name,
            "direction": billing_ledger.direction_from_sender(message),
            "category": category,
            "message_key_hash": key,
            "subject": str(message.get("subject") or ""),
            "received_utc": str(message.get("receivedDateTime") or ""),
            "sent_utc": str(message.get("sentDateTime") or ""),
            "pdf_destination": str(upload_result.get("_destination") or upload_result.get("destination") or pdf_destination),
            "attachment_destinations": "; ".join(attachment_destinations),
            "document_mode": mode_label,
            "billing_details": "",
            "status": "dry_run" if dry_run else ("held" if held else "printed"),
            "rule": message_rule_id(message),
            "notes": f"explicit_target; rule={message_rule_id(message)}" + (f"; {attachment_note}" if attachment_note else "") + (f"; skip:already_saved x{len(attachments_already_saved)}" if attachments_already_saved else ""),
        }
        if held and not dry_run:
            result["email_filing"] = {
                "held": True,
                "reason": email_filing_hold.REASON,
                "would_file": {"email_pdf": row["pdf_destination"], "attachments": list(attachment_destinations), "direction": row["direction"], "category": category},
            }
        elif not dry_run:
            append_jsonl(REGISTER_JSONL, row)
            append_csv(REGISTER_CSV, row)
            mark_processed(state, key, row)
            state["updated_utc"] = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
            write_state(state, STATE_PATH)
        if not dry_run and str(matter_id).isdigit():
            bill_direction = billing_ledger.direction_from_sender(message)
            if billing_ledger.is_court_email(message, bill_direction):
                from billing import billing_items

                noa_billed = bool(billing_items.item_id_for_work(str(matter_id), "court-pack:noa", "routine_letter_out"))
                attachment_count = len(attachments) + len(own_not_saved)
                attachments_counted = not (bool(message.get("hasAttachments")) and attachment_count == 0)
                result["billing_ledger"] = billing_ledger.record_court_email_ledger(
                    matter_id=str(matter_id),
                    client_name=client_name,
                    group=billing_ledger.billing_group(category, target_folder),
                    message=message,
                    attachment_count=attachment_count,
                    skip_attachments=1 if noa_billed else 0,
                    document_url="" if held else graph_files.short_link_for_item(upload_result, access_token=files_token),
                )
                if not attachments_counted:
                    result["billing_ledger"]["attachments_not_counted"] = True
                result["processed"].append(row)
                return result
            result["billing_ledger"] = billing_ledger.record_ledger_for_matter(
                matter_id=str(matter_id),
                client_name=client_name,
                group=billing_ledger.billing_group(category, target_folder),
                direction=bill_direction,
                message=message,
                pages=letter_pages(filed_locals),
                document_url="" if held else graph_files.short_link_for_item(upload_result, access_token=files_token),
                auto_reply=is_auto_reply(str(message.get("subject") or "")) or is_automatic_reply(message),
            )
        result["processed"].append(row)
        return result
    finally:
        if tmp_dir.exists() and not dry_run:
            shutil.rmtree(tmp_dir)


def letter_pages(paths: Sequence[Path]) -> int | None:
    from documents import hearing_bundle_lookup

    total = 0
    try:
        for path in paths:
            if Path(path).suffix.lower() != ".pdf":
                return None
            total += int(hearing_bundle_lookup.count_pdf_pages(Path(path)))
    except Exception:
        return None
    return total or None


def since_iso(days: int, explicit: str = "") -> str:
    if explicit:
        raw = explicit.strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return f"{raw}T00:00:00Z"
        return raw
    start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=max(1, int(days or 3)))
    return start.isoformat().replace("+00:00", "Z")


def make_graph_client(args: Any) -> GraphClient:
    return GraphClient(
        tenant_id=_must(getattr(args, "tenant_id", "") or os.getenv("GRAPH_TENANT_ID", ""), "GRAPH_TENANT_ID"),
        client_id=_must(
            getattr(args, "client_id", "") or os.getenv("GRAPH_MAIL_CLIENT_ID", os.getenv("GRAPH_CLIENT_ID", "")),
            "GRAPH_MAIL_CLIENT_ID or GRAPH_CLIENT_ID",
        ),
        client_secret=_must(
            getattr(args, "client_secret", "") or os.getenv("GRAPH_MAIL_CLIENT_SECRET", os.getenv("GRAPH_CLIENT_SECRET", "")),
            "GRAPH_MAIL_CLIENT_SECRET or GRAPH_CLIENT_SECRET",
        ),
        mailbox_upn=_must(getattr(args, "mailbox_upn", "") or os.getenv("GRAPH_MAILBOX_UPN", ""), "GRAPH_MAILBOX_UPN"),
        max_retries=max(0, int(getattr(args, "max_retries", 5) or 5)),
        retry_base_seconds=max(0.1, float(getattr(args, "retry_base_seconds", 0.8) or 0.8)),
    )


def run_poll(args: Any) -> dict[str, Any]:
    bootstrap_runtime_env("poll")
    index_path = Path(getattr(args, "index_path", "") or INDEX_PATH)
    index_items = load_onedrive_index(index_path, folders_only=True)
    matters = load_allowed_matters(getattr(args, "client", "") or "", index_items=index_items)
    client = make_graph_client(args)
    messages = collect_messages(
        client,
        since_iso(int(getattr(args, "since_days", 3) or 3), getattr(args, "since_iso", "") or ""),
        int(getattr(args, "top", 50) or 50),
        getattr(args, "message_id", "") or "",
    )
    if messages and index_path == INDEX_PATH:
        index_items = load_onedrive_index(index_path)
    files_token = graph_files.token()
    result = process_messages(
        client=client,
        files_token=files_token,
        matters=matters,
        messages=messages,
        index_items=index_items,
        dry_run=bool(getattr(args, "dry_run", False)),
        max_messages=max(1, int(getattr(args, "max_messages", 20) or 20)),
        document_mode=str(getattr(args, "document_mode", "") or ""),
    )
    result["allowed_matters"] = len(matters)
    result["candidate_messages"] = len(messages)
    record_runtime("email-print-archive poll", ["tools/agents/email_print_archive.py", str(INDEX_PATH)], [str(STATE_PATH), str(REGISTER_JSONL), str(REGISTER_CSV)], result)
    return result


def subscription_expiration(hours: int) -> str:
    expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=max(1, min(int(hours or 48), 70)))
    return expires.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def list_subscriptions(client: GraphClient) -> list[dict[str, Any]]:
    payload = client.graph("GET", "/subscriptions")
    return [row for row in payload.get("value", []) or [] if isinstance(row, dict)]


CLIENT_STATE_ENV = "CASEFORGE_GRAPH_WEBHOOK_CLIENT_STATE"


def require_webhook_client_state(args: Any) -> str:
    value = str(getattr(args, "client_state", "") or os.getenv(CLIENT_STATE_ENV, "")).strip()
    if not value:
        raise SystemExit(
            f"Refusing webhook mode: no clientState secret. Set --client-state or {CLIENT_STATE_ENV}."
        )
    return value


def client_state_matches(notification: dict[str, Any], expected: str) -> bool:
    if not expected:
        return False
    supplied = str(notification.get("clientState") or "").strip()
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


def ensure_subscriptions(args: Any) -> dict[str, Any]:
    bootstrap_runtime_env("renew-subscriptions")
    notification_url = str(getattr(args, "notification_url", "") or os.getenv("CASEFORGE_EMAIL_PRINT_WEBHOOK_URL", "")).strip()
    if not notification_url:
        raise SystemExit("Missing webhook URL. Set --notification-url or CASEFORGE_EMAIL_PRINT_WEBHOOK_URL.")
    client_state = require_webhook_client_state(args)
    folders = [part.strip() for part in str(getattr(args, "folders", "Inbox,SentItems") or "").split(",") if part.strip()]
    client = make_graph_client(args)
    mailbox = _must(getattr(args, "mailbox_upn", "") or os.getenv("GRAPH_MAILBOX_UPN", ""), "GRAPH_MAILBOX_UPN")
    existing = list_subscriptions(client)
    created: list[dict[str, Any]] = []
    renewed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for folder in folders:
        resource = f"users/{mailbox}/mailFolders('{folder}')/messages"
        match = next((row for row in existing if str(row.get("resource") or "").lower() == resource.lower()), None)
        expiration = subscription_expiration(int(getattr(args, "renew_hours", 48) or 48))
        if match:
            sub_id = str(match.get("id") or "")
            raw_exp = str(match.get("expirationDateTime") or "")
            try:
                current_exp = dt.datetime.fromisoformat(raw_exp.replace("Z", "+00:00"))
            except ValueError:
                current_exp = dt.datetime.now(dt.timezone.utc)
            if current_exp - dt.datetime.now(dt.timezone.utc) <= dt.timedelta(hours=int(getattr(args, "renew_before_hours", 24) or 24)):
                if bool(getattr(args, "dry_run", False)):
                    renewed.append({"id": sub_id, "resource": resource, "dry_run": True, "expirationDateTime": expiration})
                else:
                    payload = client.graph("PATCH", f"/subscriptions/{urllib.parse.quote(sub_id, safe='')}", json_body={"expirationDateTime": expiration})
                    renewed.append(payload or {"id": sub_id, "resource": resource, "expirationDateTime": expiration})
            else:
                skipped.append({"id": sub_id, "resource": resource, "expirationDateTime": raw_exp})
            continue
        body = {
            "changeType": "created,updated",
            "notificationUrl": notification_url,
            "resource": resource,
            "expirationDateTime": expiration,
            "clientState": client_state,
        }
        if bool(getattr(args, "dry_run", False)):
            created.append({"dry_run": True, **body})
        else:
            created.append(client.graph("POST", "/subscriptions", json_body=body))
    result = {"created": created, "renewed": renewed, "skipped": skipped}
    record_runtime("email-print-archive renew-subscriptions", ["tools/agents/email_print_archive.py"], [], result)
    return result


def run_daemon(args: Any) -> dict[str, Any]:
    completed = 0
    last: dict[str, Any] = {}
    while True:
        last = run_poll(args)
        completed += 1
        if int(getattr(args, "max_loops", 0) or 0) and completed >= int(getattr(args, "max_loops", 0) or 0):
            return {"loops": completed, "last": last}
        time.sleep(max(5, int(getattr(args, "poll_seconds", 60) or 60)))


def extract_message_id_from_notification(notification: dict[str, Any]) -> str:
    resource_data = notification.get("resourceData") or {}
    if isinstance(resource_data, dict) and resource_data.get("id"):
        return str(resource_data.get("id") or "").strip()
    resource = str(notification.get("resource") or "").strip()
    match = re.search(r"/messages(?:\('([^']+)'\)|/([^/?]+))", resource, flags=re.IGNORECASE)
    if not match:
        return ""
    return urllib.parse.unquote(match.group(1) or match.group(2) or "").strip()


def enqueue_webhook_notification(notification: dict[str, Any], args: Any) -> dict[str, Any]:
    from agents import job_queue

    message_id = extract_message_id_from_notification(notification)
    resource = str(notification.get("resource") or "")
    change_type = str(notification.get("changeType") or "")
    payload = {
        "source": "graph-webhook",
        "message_id": message_id,
        "since_days": int(getattr(args, "since_days", 1) or 1),
        "top": int(getattr(args, "top", 25) or 25),
        "max_messages": int(getattr(args, "max_messages", 10) or 10),
        "dry_run": bool(getattr(args, "dry_run", False)),
    }
    idempotency_source = "|".join(
        [
            str(notification.get("subscriptionId") or ""),
            change_type,
            resource,
            message_id,
            str(notification.get("sequenceNumber") or ""),
        ]
    )
    idempotency_key = hashlib.sha1(idempotency_source.encode("utf-8")).hexdigest()
    job, created = job_queue.enqueue_job(
        "email-print-archive",
        payload,
        created_user="graph-webhook",
        idempotency_key=f"email-print-webhook:{idempotency_key}",
        db_path=getattr(args, "db_path", "") or None,
    )
    return {"job_id": job.get("job_id", ""), "created": created, "message_id": message_id}


def run_webhook_server(args: Any) -> dict[str, Any]:
    bootstrap_runtime_env("webhook-server")
    expected_client_state = require_webhook_client_state(args)
    max_notifications = max(0, int(getattr(args, "max_notifications", 0) or 0))
    state = {"accepted": 0, "rejected": 0, "jobs": []}

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "CaseForgeEmailPrintWebhook/1.0"

        def log_message(self, fmt: str, *values: object) -> None:
            if bool(getattr(args, "verbose", False)):
                super().log_message(fmt, *values)

        def _send_text(self, status: int, text: str, content_type: str = "text/plain") -> None:
            body = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            token = str((query.get("validationToken") or [""])[0])
            if token:
                self._send_text(200, token)
                return
            self._send_text(200, json.dumps({"ok": True, **state}), "application/json")

        def do_POST(self) -> None:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            token = str((query.get("validationToken") or [""])[0])
            if token:
                self._send_text(200, token)
                return
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except json.JSONDecodeError:
                state["rejected"] += 1
                self._send_text(400, "Invalid JSON")
                return
            notifications = payload.get("value") if isinstance(payload, dict) else []
            if not isinstance(notifications, list):
                notifications = []
            accepted: list[dict[str, Any]] = []
            for notification in notifications:
                if not isinstance(notification, dict):
                    continue
                if not client_state_matches(notification, expected_client_state):
                    state["rejected"] += 1
                    continue
                job_result = enqueue_webhook_notification(notification, args)
                accepted.append(job_result)
                state["jobs"].append(job_result)
                state["accepted"] += 1
                if max_notifications and state["accepted"] >= max_notifications:
                    self.server.should_stop = True
            self._send_text(202, json.dumps({"accepted": accepted}, ensure_ascii=False), "application/json")

    host = str(getattr(args, "host", "127.0.0.1") or "127.0.0.1")
    port = int(getattr(args, "port", 8787) or 8787)
    httpd = http.server.ThreadingHTTPServer((host, port), Handler)
    httpd.should_stop = False
    try:
        while not getattr(httpd, "should_stop", False):
            httpd.handle_request()
    finally:
        httpd.server_close()
    record_runtime("email-print-archive webhook-server", ["tools/agents/email_print_archive.py"], ["ops/caseforge-ops.sqlite3"], state)
    return state


def record_runtime(command: str, files_read: Sequence[str], files_written: Sequence[str], metrics: dict[str, Any]) -> None:
    try:
        from telemetry_sqlite import record_runtime_event, utc_now_z

        record_runtime_event(
            {
                "timestamp": utc_now_z(),
                "event_name": "email_print_archive",
                "runtime_label": os.getenv("CASEFORGE_RUNTIME_LABEL", ""),
                "model_label": os.getenv("CASEFORGE_MODEL_LABEL", ""),
                "command": command,
                "files_read": list(files_read),
                "files_written": list(files_written),
                "metrics": metrics,
            }
        )
    except Exception:
        pass


class TransientMessageErrors(RuntimeError):

    transient = True


def _is_transient_job_failure(exc: BaseException) -> bool:
    if getattr(exc, "transient", False) is True:
        return True
    if isinstance(exc, GraphError) and int(getattr(exc, "status", 0) or 0) in TRANSIENT_JOB_STATUSES:
        return True
    status = int(getattr(exc, "code", 0) or 0)
    if status in TRANSIENT_JOB_STATUSES:
        return True
    text = f"{type(exc).__name__}: {exc}"
    if isinstance(exc, subprocess.CalledProcessError):
        text = " ".join([text, str(exc.stderr or ""), str(exc.stdout or "")])
    return bool(TRANSIENT_JOB_ERROR_RE.search(text))


def _transient_retry_after_utc(attempts: int, *, base_seconds: int, max_seconds: int) -> str:
    exponent = max(0, int(attempts or 1) - 1)
    delay = min(max_seconds, max(1, base_seconds) * (2**exponent))
    retry_at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=delay)
    return retry_at.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _schedule_transient_retry(
    job: dict[str, Any],
    exc: BaseException,
    *,
    payload: dict[str, Any],
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    from agents import job_queue

    attempts = int(job.get("attempts") or 0)
    max_attempts = max(1, int(payload.get("max_job_attempts", 3) or 3))
    if attempts >= max_attempts or not _is_transient_job_failure(exc):
        return None
    base_seconds = max(1, int(payload.get("transient_retry_base_seconds", 60) or 60))
    max_seconds = max(base_seconds, int(payload.get("transient_retry_max_seconds", 600) or 600))
    retry_after_utc = _transient_retry_after_utc(attempts, base_seconds=base_seconds, max_seconds=max_seconds)
    state = dict(job.get("state") or {})
    state.update(
        {
            "retry_after_utc": retry_after_utc,
            "retry_attempt": attempts,
            "retry_max_attempts": max_attempts,
            "retry_reason": "transient_graph_failure",
            "last_error": str(exc)[:800],
        }
    )
    return job_queue.update_job(
        str(job["job_id"]),
        status="queued",
        state=state,
        error_text=str(exc),
        event_type="retry_scheduled",
        event_message="Transient email print/archive failure; retry scheduled.",
        event_payload={
            "attempt": attempts,
            "max_attempts": max_attempts,
            "retry_after_utc": retry_after_utc,
            "error_type": type(exc).__name__,
            "error_text": str(exc)[:800],
        },
        db_path=db_path,
    )


def failure_text(exc: BaseException) -> str:
    import traceback

    text = str(exc)
    url = str(getattr(exc, "url", "") or getattr(exc, "filename", "") or "")
    if url.startswith("http"):
        text += f" for {urllib.parse.unquote(url.split('?', 1)[0])}"
    ours = [f for f in traceback.extract_tb(exc.__traceback__) if "/tools/" in f.filename.replace("\\", "/")]
    if ours:
        text += f" at {Path(ours[-1].filename).name}:{ours[-1].lineno} in {ours[-1].name}"
    return text


def run_email_print_archive_job(job: dict[str, Any], *, db_path: str | Path | None = None):
    from agents import job_queue

    bootstrap_runtime_env("job")
    payload = dict(job.get("payload") or {})
    args = type(
        "EmailPrintJobArgs",
        (),
        {
            "client": payload.get("client", ""),
            "message_id": payload.get("message_id", ""),
            "since_iso": payload.get("since_iso", ""),
            "since_days": int(payload.get("since_days", 3) or 3),
            "top": int(payload.get("top", 50) or 50),
            "max_messages": int(payload.get("max_messages", 20) or 20),
            "dry_run": bool(payload.get("dry_run", False)),
            "document_mode": payload.get("document_mode", ""),
            "index_path": payload.get("index_path", str(INDEX_PATH)),
            "tenant_id": payload.get("tenant_id", ""),
            "client_id": payload.get("client_id", ""),
            "client_secret": payload.get("client_secret", ""),
            "mailbox_upn": payload.get("mailbox_upn", ""),
            "max_retries": int(payload.get("max_retries", 5) or 5),
            "retry_base_seconds": float(payload.get("retry_base_seconds", 0.8) or 0.8),
        },
    )()
    try:
        explicit_target = payload.get("explicit_target")
        if isinstance(explicit_target, dict):
            client = make_graph_client(args)
            messages = collect_messages(client, "", int(payload.get("top", 1) or 1), str(payload.get("message_id") or ""))
            if not messages:
                raise RuntimeError("Graph did not return the explicit target message.")
            result = process_explicit_target_message(
                client=client,
                files_token=graph_files.token(),
                message=messages[0],
                target=dict(explicit_target or {}),
                dry_run=bool(payload.get("dry_run", False)),
                document_mode=str(payload.get("document_mode") or ""),
                held=email_filing_hold.holds_job(job),
            )
            record_runtime(
                "email-print-archive explicit target",
                ["tools/agents/email_print_archive.py"],
                [str(STATE_PATH), str(REGISTER_JSONL), str(REGISTER_CSV)],
                result,
            )
        elif email_filing_hold.holds_job(job):
            result = {"processed": [], "skipped": [], "errors": [], "email_filing": {"held": True, "reason": email_filing_hold.REASON, "would_file": "a mailbox scan, not run"}}
        else:
            result = run_poll(args)
    except Exception as exc:
        retry_job = _schedule_transient_retry(job, exc, payload=payload, db_path=db_path)
        if retry_job is not None:
            record_runtime(
                "email-print-archive transient retry",
                ["tools/agents/email_print_archive.py"],
                ["ops/caseforge-ops.sqlite3"],
                {
                    "job_id": str(job.get("job_id") or ""),
                    "attempt": int(job.get("attempts") or 0),
                    "retry_after_utc": str((retry_job.get("state") or {}).get("retry_after_utc") or ""),
                    "error_type": type(exc).__name__,
                },
            )
            return retry_job
        why = failure_text(exc)
        job_queue.update_job(
            str(job["job_id"]),
            status="failed",
            error_text=why,
            event_type="failed",
            event_message=why,
            db_path=db_path,
        )
        raise
    job_queue.add_artifact(str(job["job_id"]), "email-print-result", "Email print/archive result", result, db_path=db_path)
    errors = [e for e in result.get("errors") or [] if isinstance(e, dict)]
    transient = [e for e in errors if e.get("transient")]
    if transient:
        exc = TransientMessageErrors(f"{len(transient)} message(s) not filed for a passing fault: {str(transient[0].get('error') or '')[:300]}")
        retry_job = _schedule_transient_retry(job, exc, payload=payload, db_path=db_path)
        if retry_job is not None:
            return retry_job
        return job_queue.update_job(
            str(job["job_id"]), status="failed", state=result, error_text=str(exc), event_type="failed", event_message=str(exc), event_payload=result, db_path=db_path,
        )
    held = (result.get("email_filing") or {}).get("held")
    message = "Email filing on hold: not filed, billed as usual" if held else "Email print/archive completed"
    if errors and not held:
        message += f", with {len(errors)} error(s): " + "; ".join(sorted({str(e.get("error") or "")[:80] for e in errors}))[:400]
    return job_queue.update_job(
        str(job["job_id"]),
        status="done",
        state=result,
        event_type="done",
        event_message=message,
        event_payload=result,
        db_path=db_path,
    )


def _add_graph_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--tenant-id", default="")
    parser.add_argument("--client-id", default="")
    parser.add_argument("--client-secret", default="")
    parser.add_argument("--mailbox-upn", default="")
    parser.add_argument("--max-retries", type=int, default=5)
    parser.add_argument("--retry-base-seconds", type=float, default=0.8)


def _add_poll_args(parser: argparse.ArgumentParser) -> None:
    _add_graph_args(parser)
    parser.add_argument("--client", default="", help="Restrict to one allow-listed client/matter.")
    parser.add_argument("--message-id", default="", help="Process one Graph message id.")
    parser.add_argument("--since-days", type=int, default=3)
    parser.add_argument("--since-iso", default="")
    parser.add_argument("--top", type=int, default=50)
    parser.add_argument("--max-messages", type=int, default=20)
    parser.add_argument("--index-path", default=str(INDEX_PATH))
    parser.add_argument("--document-mode", default="", choices=["", "invoice_fee_note"])
    parser.add_argument("--dry-run", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the CaseForge email print/archive worker.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_poll = sub.add_parser("poll", help="Poll Inbox/SentItems and print matched allow-listed emails.")
    _add_poll_args(p_poll)

    p_daemon = sub.add_parser("daemon", help="Run polling repeatedly.")
    _add_poll_args(p_daemon)
    p_daemon.add_argument("--poll-seconds", type=int, default=60)
    p_daemon.add_argument("--max-loops", type=int, default=0)

    p_webhook = sub.add_parser("webhook-server", help="Receive Graph notifications and enqueue email print/archive jobs.")
    p_webhook.add_argument("--host", default="127.0.0.1")
    p_webhook.add_argument("--port", type=int, default=8787)
    p_webhook.add_argument("--client-state", default="")
    p_webhook.add_argument("--since-days", type=int, default=1)
    p_webhook.add_argument("--top", type=int, default=25)
    p_webhook.add_argument("--max-messages", type=int, default=10)
    p_webhook.add_argument("--dry-run", action="store_true")
    p_webhook.add_argument("--db-path", default="")
    p_webhook.add_argument("--max-notifications", type=int, default=0)
    p_webhook.add_argument("--verbose", action="store_true")

    p_sub = sub.add_parser("renew-subscriptions", help="Create or renew Microsoft Graph webhook subscriptions.")
    _add_graph_args(p_sub)
    p_sub.add_argument("--notification-url", default="")
    p_sub.add_argument("--client-state", default="")
    p_sub.add_argument("--folders", default="Inbox,SentItems")
    p_sub.add_argument("--renew-hours", type=int, default=48)
    p_sub.add_argument("--renew-before-hours", type=int, default=24)
    p_sub.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    bootstrap_runtime_env(args.cmd)
    if args.cmd == "poll":
        result = run_poll(args)
    elif args.cmd == "daemon":
        if email_filing_hold.is_held()[0]:
            result = {"email_filing": {"held": True, "reason": email_filing_hold.REASON}}
        else:
            result = run_daemon(args)
    elif args.cmd == "webhook-server":
        result = run_webhook_server(args)
    elif args.cmd == "renew-subscriptions":
        result = ensure_subscriptions(args)
    else:
        parser.error("unknown command")
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
