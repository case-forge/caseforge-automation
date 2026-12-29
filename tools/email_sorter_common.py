#!/usr/bin/env python3

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
import firm_pack

def _load_routing_config() -> dict:
    candidate = firm_pack.path("context", "email-routing-rules.json")
    try:
        return json.loads(candidate.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _merge_list(config: dict, key: str, default: tuple) -> tuple:
    extras = [v for v in config.get(key, []) if v not in default]
    return default + tuple(extras) if extras else default


_ROUTING_CONFIG: dict = _load_routing_config()

_OVERRIDES_TTL_SECONDS = 60.0
_overrides_cache: dict = {"at": 0.0, "data": None}


def _overrides() -> dict:
    now = time.monotonic()
    if _overrides_cache["data"] is None or now - _overrides_cache["at"] >= _OVERRIDES_TTL_SECONDS:
        try:
            from mail_intake import routing_overrides

            data = routing_overrides.load()
        except Exception:
            data = {"add": {}, "remove": {}}
        _overrides_cache.update(at=now, data=data)
    return _overrides_cache["data"]


def reload() -> None:
    _overrides_cache.update(at=0.0, data=None)


class _LiveList(Sequence):

    def __init__(self, name: str, base: tuple):
        self._name, self._base = name, base

    def _now(self) -> tuple:
        from mail_intake import routing_overrides

        try:
            return tuple(routing_overrides.apply(self._name, self._base, _overrides()))
        except Exception:
            return self._base

    def __getitem__(self, index):
        return self._now()[index]

    def __len__(self) -> int:
        return len(self._now())

    def __iter__(self):
        return iter(self._now())

    def __contains__(self, item) -> bool:
        return item in self._now()

    def __add__(self, other):
        return self._now() + tuple(other)

    def __radd__(self, other):
        return tuple(other) + self._now()

    def __eq__(self, other) -> bool:
        return self._now() == (tuple(other) if isinstance(other, (list, tuple, _LiveList)) else other)

    def __hash__(self) -> int:
        return hash(self._now())

    def __repr__(self) -> str:
        return f"_LiveList({self._name!r}, {self._now()!r})"


def _live_list(config: dict, key: str, default: tuple) -> _LiveList:
    return _LiveList(key, _merge_list(config, key, default))

PROCESSED_BUCKETS = (
    "Junk",
    "Junk/Auto Replies",
    "Junk/Newsletters",
    "Legal Aid Confirmation",
    "CCMS Allocation",
    "Court",
    "Counsel",
    "Clients",
    "ReferralPartner",
    "Flagged for Review",
    "Process Server",
    "Drug Test Labs",
    "GP",
    "School",
    "Contact Centre",
    "Police",
    "Work Experience",
)


def _route_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _folder_slug(value: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", str(value or ""))
    return "-".join(word[:1].upper() + word[1:] for word in words) or "Other"

_CHAMBERS_DOMAINS_DEFAULT = (
    "chambers.example",
    "12oldsquare.com",
    "onepumpcourt.co.uk",
    "10kbw.co.uk",
    "33br.co.uk",
    "1gc.com",
    "harcourtchambers.co.uk",
    "stjohnsbuildings.co.uk",
    "exchangechambers.co.uk",
    "kenworthys.co.uk",
    "newbailey.com",
    "18sjs.com",
    "deanscourt.co.uk",
    "centralchambers.co.uk",
    "lhchambers.co.uk",
    "7hs.co.uk",
    "nsqb.co.uk",
    "parklaneplowden.com",
    "parklaneplowden.co.uk",
    "derestreet.co.uk",
    "broadwayhouse.co.uk",
    "39parksquare.com",
    "trinitychambers.co.uk",
    "newparkcourt.co.uk",
    "fountainchambers.co.uk",
    "cornwallstreet.co.uk",
    "stmarysfamily.co.uk",
    "st-philips.com",
    "no5.com",
    "kchgardensquare.co.uk",
    "regentchambers.co.uk",
    "northampton-chambers.co.uk",
    "2newstreet.co.uk",
    "kingsbench.co.uk",
    "2kbw.com",
    "no18chambers.com",
    "becket-chambers.co.uk",
    "pumpcourtchambers.com",
    "fennerschambers.com",
    "ealaw.co.uk",
    "guildfordchambers.com",
    "3pb.co.uk",
    "qsc.law",
    "magdalenchambers.co.uk",
    "kbgchambers.co.uk",
    "albionchambers.co.uk",
)
CHAMBERS_DOMAINS = _live_list(_ROUTING_CONFIG, "chambers_domains", _CHAMBERS_DOMAINS_DEFAULT)

_COURT_DOMAINS_DEFAULT = ("justice.gov.uk", "ejudiciary.net", "hmcts.net")
COURT_DOMAINS = _live_list(_ROUTING_CONFIG, "court_domains", _COURT_DOMAINS_DEFAULT)

_REFERRALPARTNER_ADDRESSES_DEFAULT = ("support@referrer.example", "advice@referrer.example")
REFERRALPARTNER_ADDRESSES = _live_list(_ROUTING_CONFIG, "referralpartner_addresses", _REFERRALPARTNER_ADDRESSES_DEFAULT)

REFERRAL_SOURCE_ADDRESSES: Dict[str, Tuple[str, ...]] = {
    "ReferralPartner": REFERRALPARTNER_ADDRESSES,
}


def match_referral_source(fields: Sequence[str]) -> str:
    for source_name, addresses in REFERRAL_SOURCE_ADDRESSES.items():
        if any_address_match(fields, addresses):
            return source_name
    return ""

_DOCUMENSO_ADDRESSES_DEFAULT = ("no-reply@example.net",)
DOCUMENSO_ADDRESSES = _live_list(_ROUTING_CONFIG, "documenso_addresses", _DOCUMENSO_ADDRESSES_DEFAULT)

_ESIGN_SENDERS_DEFAULT: Dict[str, Tuple[str, ...]] = {
    "DocuSign": ("docusign.net", "docusign.com"),
    "DocuSeal": ("docuseal.com", "docuseal.co"),
    "Documenso": ("documenso.com", *DOCUMENSO_ADDRESSES),
}


def _merge_esign_senders(config: dict) -> Dict[str, Tuple[str, ...]]:
    merged = dict(_ESIGN_SENDERS_DEFAULT)
    extra = config.get("esign_senders")
    if isinstance(extra, dict):
        for service, values in extra.items():
            if isinstance(values, list):
                merged[str(service)] = _merge_list({"v": [str(v).lower() for v in values]}, "v", merged.get(str(service), ()))
    return merged


ESIGN_SENDERS = _merge_esign_senders(_ROUTING_CONFIG)


def match_esign_service(sender_fields: Sequence[str]) -> str:
    for service, entries in ESIGN_SENDERS.items():
        addresses = [e for e in entries if "@" in e]
        domains = [e for e in entries if "@" not in e]
        if (addresses and any_address_match(sender_fields, addresses)) or (domains and any_domain_match(sender_fields, domains)):
            return service
    return ""

AUTO_REPLY_PATTERNS = (
    "auto reply",
    "auto response",
    "automatic reply",
    "out of office",
    "undeliverable:",
    "delivery status notification",
)

DELIVERY_FAILURE_PATTERNS = (
    "undeliverable:",
    "delivery status notification",
    "delivery has failed",
    "delivery failed",
    "delivery delayed",
    "failure notice",
    "returned mail",
    "mail delivery system",
    "mailer-daemon",
    "postmaster",
    "couldn't be delivered",
    "could not be delivered",
    "unable to deliver",
    "recipient address rejected",
)

NEWSLETTER_PATTERNS = _live_list(_ROUTING_CONFIG, "newsletter_patterns", (
    "newsletter",
    "webinar",
    "marketing",
    "thriving",
    "growth starts with experience",
    "pii market",
    "your weekly wpforms summary",
    "some plugins were automatically updated",
))

GENERIC_VENDOR_MARKETING_PATTERNS = (
    "is your drug & alcohol testing strategy leaving gaps",
    "is your drug and alcohol testing strategy leaving gaps",
)

JUNK_SUBJECT_PATTERNS = _live_list(_ROUTING_CONFIG, "junk_subject_patterns", (
    "auto reply",
    "auto response",
    "automatic reply",
    "some plugins were automatically updated",
    "your weekly wpforms summary",
    "undeliverable:",
    "delivery status notification",
    "pii market",
    "growth starts with experience",
))

LEGAL_AID_PATTERNS = (
    "ccms submission confirmation",
    "we've received your application",
    "we have received your application",
)

MARKETING_HINTS = (
    "webinar",
    "newsletter",
    "marketing",
    "thriving",
)

BULK_SENDER_PATTERNS = _live_list(_ROUTING_CONFIG, "bulk_sender_patterns", (
    "noreply@", "no-reply@", "no_reply@", "donotreply@", "do-not-reply@",
    "do_not_reply@", "newsletter@", "newsletters@", "mailer@", "mailing@",
    "bounce@", "bounces@", "notification@", "notifications@", "updates@",
    "marketing@", "news@",
))

BULK_BODY_MARKERS = _live_list(_ROUTING_CONFIG, "bulk_body_markers", (
    "unsubscribe",
    "view in browser",
    "view this email in your browser",
    "view it in your web browser",
    "manage your preferences",
    "email preferences",
    "update your subscription",
    "you are receiving this email",
    "you're receiving this email",
    "daily newsletter",
    "weekly newsletter",
))

WORK_EXPERIENCE_PATTERNS = _live_list(_ROUTING_CONFIG, "work_experience_patterns", (
    "work experience",
    "job application",
    "internship",
    "paralegal application",
    "cv attached",
    "cover letter",
    "training contract",
    "vacancy",
    "graduate role",
    "pupillage",
))

WORK_EXPERIENCE_EXCLUDE_PATTERNS = (
    "hearing on",
    "bundle for hearing",
    "non-molestation",
    "without notice",
    "application for non-molestation",
    "application for prohibited steps",
    "request for counsel",
    "pf logging",
    "case no",
    "-v-",
)

CLIENT_CASE_SIGNAL_PATTERNS = (
    "case no",
    "case number",
    "applicant",
    "respondent",
    "hearing",
    "fl401",
    "c100",
    "non-mol",
    "non molestation",
    "prohibited steps",
    "child arrangements",
    "occupation order",
    "matter no",
    "laa ref",
    "your matter with us",
    "request from respondent/correspondence",
)

WEAK_CASE_SIGNAL_PATTERNS = ("applicant", "respondent", "hearing")

CASE_REFERENCE_RE = re.compile(
    r"\b([A-Z]{1,3}\d{2}[A-Z]\d{5}|[A-Z]{2}\d{2}[A-Z]\d{5}|\d{4}-\d{4}-\d{4}-\d{4})\b",
    re.IGNORECASE,
)

FAMILY_CASE_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2}\d{2})([A-Za-z])(\d{5})(?![A-Za-z0-9])")

CARE_PROCEEDINGS_TYPE_LETTER = "C"


def family_case_numbers(text: Any) -> List[Tuple[str, str]]:
    seen: List[Tuple[str, str]] = []
    for match in FAMILY_CASE_NUMBER_RE.finditer(str(text or "")):
        number = match.group(0).upper()
        entry = (number, match.group(2).upper())
        if entry not in seen:
            seen.append(entry)
    return seen


def care_case_numbers(text: Any) -> List[str]:
    return [number for number, letter in family_case_numbers(text) if letter == CARE_PROCEEDINGS_TYPE_LETTER]


PROCESS_SERVER_DOMAINS = _live_list(_ROUTING_CONFIG, "process_server_domains", (
    "process-server.example",
    "process-server.example",
))

PROCESS_SERVER_KEYWORDS = _live_list(_ROUTING_CONFIG, "process_server_keywords", (
    "statement of service",
    "personal service",
    "process server",
    "service of documents",
))

PROCESS_SERVER_SOURCE_KEYWORDS = _live_list(_ROUTING_CONFIG, "process_server_source_keywords", (
    "process server",
    "process serving",
    "example process",
    "example process servers",
    "service agent",
    "enquiry agent",
))

FILING_STATEMENT_OF_SERVICE_RE = re.compile(
    r"\b(?:fil(?:e|ed|ing)|lodg(?:e|ed|ing)|send(?:ing)?)\b.{0,80}"
    r"\b(?:statement of service|certificate of service|service statement|sos|soas)\b"
    r"|"
    r"\b(?:statement of service|certificate of service|service statement|sos|soas)\b.{0,80}"
    r"\b(?:for filing|filed|filing|lodged|lodging|to court|with the court)\b",
    re.IGNORECASE,
)

PROCESS_SERVER_MULTI_STATEMENT_RE = re.compile(
    r"\bstatements?\s+from\s+example\s+process\s+support\s+ltd\b",
    re.IGNORECASE,
)

PROCESS_SERVER_SUPPORT_RE = re.compile(
    r"\bexample\s+process\s+support\s+ltd\b|\bexample\s+process\b|process-server\.example|process-server\.example",
    re.IGNORECASE,
)

CLIENT_SOLICITOR_TRANSFER_RE = re.compile(
    r"\b(?:new|change(?:d|ing)?|move|moving|transfer(?:ring)?|take over|taking over|"
    r"cease(?:d)? acting|no longer acting)\b.{0,80}\b(?:solicitor|solicitors|legal representative|representative)\b"
    r"|"
    r"\b(?:solicitor|solicitors|legal representative|representative)\b.{0,80}"
    r"\b(?:new|change(?:d|ing)?|move|moving|transfer(?:ring)?|take over|taking over|cease(?:d)? acting|no longer acting)\b",
    re.IGNORECASE,
)

OPPONENT_COUNSEL_CONTEXT_RE = re.compile(
    r"\b(?:other side|other party|opponent|opposing|enemy|respondent'?s?|applicant'?s?)\s+"
    r"(?:counsel|barrister|solicitor|representative)\b"
    r"|\b(?:counsel|barrister)\s+(?:for|on behalf of)\s+the\s+(?:respondent|applicant|other side|other party)\b",
    re.IGNORECASE,
)

HOSPITAL_CORRESPONDENCE_RE = re.compile(
    r"\b(?:hospital|nhs\s+trust|foundation\s+trust|health\s+board|integrated\s+care\s+board|icb)\b",
    re.IGNORECASE,
)

HOSPITAL_DOMAINS = _live_list(_ROUTING_CONFIG, "hospital_domains", ())

HOSPITAL_SOURCE_KEYWORDS = _live_list(_ROUTING_CONFIG, "hospital_source_keywords", (
    "hospital",
    "nhs trust",
    "foundation trust",
    "health board",
    "integrated care board",
    "icb",
    "nhs resolution",
))

SOLICITOR_CONTEXT_RE = re.compile(
    r"\b(?:solicitor|solicitors|law firm|legal department|legal services|legal team|llp|limited liability partnership)\b",
    re.IGNORECASE,
)

DRUG_TEST_DOMAINS = _live_list(_ROUTING_CONFIG, "drug_test_domains", (
    "lab-one.example",
    "lab-four.example",
    "lab-two.example",
    "lab-two.example",
    "lab-three.example",
))

DRUG_TEST_KEYWORDS = _live_list(_ROUTING_CONFIG, "drug_test_keywords", (
    "drug test",
    "hair strand",
    "toxicology",
    "urinalysis",
    "urine test",
    "drug and alcohol",
    "alcohol test",
    "drug screening",
    "substance test",
))

DRUG_TEST_SOURCE_KEYWORDS = _live_list(_ROUTING_CONFIG, "drug_test_source_keywords", (
    "drug test",
    "drug testing",
    "toxicology",
    "lab one",
    "lab four",
    "lab two",
    "lab two",
    "lab three",
))

GP_DOMAINS = _live_list(_ROUTING_CONFIG, "gp_domains", (
    "nhs.net",
))

GP_KEYWORDS = _live_list(_ROUTING_CONFIG, "gp_keywords", (
    "gp report",
    "medical report",
    "medical records",
    "general practitioner",
    "gp letter",
    "medical letter",
))

GP_GENERIC_DOMAINS = {"nhs.net", "nhs.uk"}

GP_SOURCE_KEYWORDS = _live_list(_ROUTING_CONFIG, "gp_source_keywords", (
    "gp",
    "general practitioner",
    "surgery",
    "medical practice",
    "practice manager",
    "health centre",
    "doctor surgery",
    "doctors surgery",
))

SCHOOL_DOMAINS = _live_list(_ROUTING_CONFIG, "school_domains", (
    "sch.uk",
))

SCHOOL_KEYWORDS = _live_list(_ROUTING_CONFIG, "school_keywords", (
    "school report",
    "educational report",
    "headteacher",
    "head teacher",
))

SCHOOL_SOURCE_KEYWORDS = _live_list(_ROUTING_CONFIG, "school_source_keywords", (
    "school",
    "academy",
    "nursery",
    "college",
    "headteacher",
    "head teacher",
    "education",
))

CONTACT_CENTRE_DOMAINS = _live_list(_ROUTING_CONFIG, "contact_centre_domains", ())

CONTACT_CENTRE_KEYWORDS = _live_list(_ROUTING_CONFIG, "contact_centre_keywords", (
    "contact centre",
    "contact center",
    "child contact centre",
    "child contact center",
    "family contact centre",
    "family contact center",
    "supervised contact",
    "supported contact",
    "contact session",
    "contact sessions",
    "contact report",
    "contact reports",
    "contact note",
    "contact notes",
    "contact supervisor",
    "contact worker",
    "contact coordinator",
    "contact co-ordinator",
    "contact handover",
))

_OTHER_CORRESPONDENCE_ROUTE_DEFAULTS = (
    {
        "route": "Contact Centre",
        "folder": "Contact-Centre",
        "aliases": (
            "contact centre",
            "contact center",
            "child contact centre",
            "child contact center",
            "family contact centre",
            "family contact center",
            "supervised contact",
            "supported contact",
            "contact report",
            "contact reports",
            "contact note",
            "contact notes",
        ),
        "domains": CONTACT_CENTRE_DOMAINS,
        "keywords": CONTACT_CENTRE_KEYWORDS,
    },
)


def _normalise_other_route_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    route = str(raw.get("route") or raw.get("label") or "").strip()
    if not route:
        return None
    aliases = [route]
    aliases.extend(str(value).strip() for value in raw.get("aliases", []) if str(value).strip())
    domains = tuple(str(value).strip().lower() for value in raw.get("domains", []) if str(value).strip())
    keywords = tuple(str(value).strip().lower() for value in raw.get("keywords", []) if str(value).strip())
    return {
        "route": route,
        "folder": str(raw.get("folder") or _folder_slug(route)).strip() or _folder_slug(route),
        "aliases": tuple(dict.fromkeys(_route_key(alias) for alias in aliases if _route_key(alias))),
        "domains": domains,
        "keywords": keywords,
    }


def _load_other_correspondence_routes() -> tuple[dict[str, Any], ...]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in list(_OTHER_CORRESPONDENCE_ROUTE_DEFAULTS) + list(_ROUTING_CONFIG.get("other_correspondence_routes", []) or []):
        entry = _normalise_other_route_entry(raw)
        if not entry:
            continue
        key = _route_key(str(entry["route"]))
        if not key or key in seen:
            continue
        seen.add(key)
        rows.append(entry)
    return tuple(rows)


OTHER_CORRESPONDENCE_ROUTES = _load_other_correspondence_routes()


def other_correspondence_route_labels() -> tuple[str, ...]:
    return tuple(str(row["route"]) for row in OTHER_CORRESPONDENCE_ROUTES)


def other_correspondence_route_aliases() -> dict[str, str]:
    aliases: dict[str, str] = {}
    for row in OTHER_CORRESPONDENCE_ROUTES:
        route = str(row["route"])
        for alias in row.get("aliases", ()):
            aliases[str(alias)] = route
    return aliases


def is_other_correspondence_route(route: str) -> bool:
    return _route_key(route) in {_route_key(label) for label in other_correspondence_route_labels()}


def other_correspondence_folder_name(route: str) -> str:
    wanted = _route_key(route)
    for row in OTHER_CORRESPONDENCE_ROUTES:
        if _route_key(str(row["route"])) == wanted:
            return str(row.get("folder") or _folder_slug(route))
    return _folder_slug(route)


def _source_text(fields: Sequence[str]) -> str:
    return " ".join(str(field or "") for field in fields).lower()


def _source_keyword_matches(text: str, keyword: str) -> bool:
    needle = str(keyword or "").strip().lower()
    if not needle:
        return False
    if re.fullmatch(r"[a-z0-9]+", needle):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", text))
    return needle in text


def any_source_keyword_match(fields: Sequence[str], keywords: Sequence[str]) -> bool:
    text = _source_text(fields)
    return any(_source_keyword_matches(text, keyword) for keyword in keywords)


def match_other_correspondence_route(fields: Sequence[str], subject: str, body: str = "") -> str:
    for row in OTHER_CORRESPONDENCE_ROUTES:
        domains = tuple(row.get("domains") or ())
        if domains and any_domain_match(fields, domains):
            return str(row["route"])
        source_terms = tuple(row.get("aliases") or ()) + tuple(row.get("keywords") or ())
        if any_source_keyword_match(fields, source_terms):
            return str(row["route"])
    return ""


POLICE_DOMAINS = _live_list(_ROUTING_CONFIG, "police_domains", (
    "police.uk",
    "pnn.police.uk",
))

POLICE_SOURCE_KEYWORDS = _live_list(_ROUTING_CONFIG, "police_source_keywords", (
    "police",
    "constabulary",
))


def configure_stdout_utf8() -> None:
    stream = getattr(sys, "stdout", None)
    if stream is None:
        return
    try:
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        try:
            import codecs

            sys.stdout = codecs.getwriter("utf-8")(sys.stdout.buffer, "replace")
        except Exception:
            pass


def _normalise_path(raw: str) -> Path:
    expanded = os.path.expandvars(os.path.expanduser(raw.strip()))
    return Path(expanded)


def _looks_like_outlook_root(path: Path) -> bool:
    return (path / "Inbox").exists() and (path / "Processed").exists()


def resolve_outlook_root(cli_onedrive_root: str = "", cli_outlook_root: str = "") -> Path:
    candidates: List[Path] = []

    if cli_outlook_root:
        candidates.append(_normalise_path(cli_outlook_root))
    if cli_onedrive_root:
        candidates.append(_normalise_path(cli_onedrive_root))

    for env_name in ("CASEFORGE_ONEDRIVE_ROOT", "OneDriveCommercial", "OneDrive"):
        value = os.getenv(env_name, "").strip()
        if value:
            candidates.append(_normalise_path(value))

    home = Path.home()
    candidates.append(home / "OneDrive - Example Family Law LLP")

    user_profile = os.getenv("USERPROFILE", "").strip()
    if user_profile:
        candidates.append(Path(user_profile) / "OneDrive - Example Family Law LLP")

    users_root = Path("C:/Users")
    if users_root.exists():
        for p in users_root.glob("*/OneDrive - Example Family Law LLP"):
            candidates.append(p)

    seen = set()
    attempted: List[str] = []

    for candidate in candidates:
        key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        attempted.append(str(candidate))

        if not candidate.exists():
            continue

        if _looks_like_outlook_root(candidate):
            return candidate

        nested = candidate / "Automation" / "Outlook"
        if _looks_like_outlook_root(nested):
            return nested

    joined = "\n  - ".join(attempted) if attempted else "[none]"
    raise RuntimeError(
        "Could not resolve Outlook root.\n"
        "Provide --outlook-root or --onedrive-root, or set CASEFORGE_ONEDRIVE_ROOT.\n"
        f"Checked:\n  - {joined}"
    )


def ensure_processed_buckets(processed_dir: Path) -> None:
    processed_dir.mkdir(parents=True, exist_ok=True)
    for bucket in tuple(dict.fromkeys(tuple(PROCESSED_BUCKETS) + other_correspondence_route_labels())):
        (processed_dir / bucket).mkdir(parents=True, exist_ok=True)


def _to_windows_long_path(raw_path: Path) -> str:
    text = str(raw_path)
    if os.name != "nt":
        return text
    if text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    if len(text) >= 248:
        return "\\\\?\\" + text
    return text


def safe_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return -1.0


def stable_file_order(paths: Iterable[Path]) -> List[Path]:
    return sorted(paths, key=lambda p: (safe_mtime(p), p.name.lower()))


def safe_destination(dest_dir: Path, filename: str) -> Path:
    candidate = dest_dir / filename
    if not candidate.exists():
        return candidate

    stem = candidate.stem
    suffix = candidate.suffix
    i = 1
    while True:
        alt = dest_dir / f"{stem}__dup{i}{suffix}"
        if not alt.exists():
            return alt
        i += 1


def _is_retryable_io_error(exc: OSError) -> bool:
    winerror = getattr(exc, "winerror", None)
    errno = getattr(exc, "errno", None)
    message = str(exc).lower()
    if winerror in (5, 13, 32, 33):
        return True
    if errno in (13,):
        return True
    return "access is denied" in message or "permission denied" in message


def _run_with_retry(
    op,
    retry_attempts: int = 5,
    retry_delay_seconds: float = 0.25,
) -> Optional[OSError]:
    last_error: Optional[OSError] = None
    attempts = max(1, retry_attempts)
    for attempt in range(attempts):
        try:
            op()
            return None
        except OSError as exc:
            last_error = exc
            if attempt >= attempts - 1 or not _is_retryable_io_error(exc):
                break
            time.sleep(retry_delay_seconds * (2**attempt))
    return last_error


def _copy_then_delete_with_retry(
    src: Path,
    dest: Path,
    retry_attempts: int = 5,
    retry_delay_seconds: float = 0.25,
) -> Optional[str]:
    copy_error = _run_with_retry(
        lambda: shutil.copyfile(_to_windows_long_path(src), _to_windows_long_path(dest)),
        retry_attempts=retry_attempts,
        retry_delay_seconds=retry_delay_seconds,
    )
    if copy_error is not None:
        return str(copy_error)

    src_fs = _to_windows_long_path(src)
    dest_fs = _to_windows_long_path(dest)

    try:
        shutil.copystat(src_fs, dest_fs, follow_symlinks=False)
    except OSError:
        pass

    try:
        src_size = os.path.getsize(src_fs)
        dest_size = os.path.getsize(dest_fs)
    except OSError as exc:
        return str(exc)
    if src_size != dest_size:
        return f"copy verification failed (size mismatch {src_size} != {dest_size})"

    delete_error = _run_with_retry(
        lambda: os.unlink(src_fs),
        retry_attempts=retry_attempts,
        retry_delay_seconds=retry_delay_seconds,
    )
    if delete_error is not None:
        return str(delete_error)
    return None


def move_file_safe(
    src: Path,
    dest_dir: Path,
    dry_run: bool = False,
    prefer_copy_delete: bool = False,
    retry_attempts: int = 5,
    retry_delay_seconds: float = 0.25,
) -> Tuple[bool, Path, Optional[str]]:
    if dry_run:
        dest = safe_destination(dest_dir, src.name)
        return True, dest, None
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = safe_destination(dest_dir, src.name)
    if not src.exists():
        return False, dest, f"source missing: {src}"

    if prefer_copy_delete:
        copy_delete_error = _copy_then_delete_with_retry(
            src,
            dest,
            retry_attempts=retry_attempts,
            retry_delay_seconds=retry_delay_seconds,
        )
        if copy_delete_error is None:
            return True, dest, None
        if not src.exists():
            return False, dest, f"source missing: {src}"
        return False, dest, f"copy/delete failed: {copy_delete_error}"

    src_fs = _to_windows_long_path(src)
    dest_fs = _to_windows_long_path(dest)
    primary_error = _run_with_retry(
        lambda: shutil.move(src_fs, dest_fs),
        retry_attempts=retry_attempts,
        retry_delay_seconds=retry_delay_seconds,
    )
    if primary_error is None:
        return True, dest, None

    copy_delete_error = _copy_then_delete_with_retry(
        src,
        dest,
        retry_attempts=retry_attempts,
        retry_delay_seconds=retry_delay_seconds,
    )
    if copy_delete_error is None:
        return True, dest, None
    if not src.exists():
        return False, dest, f"source missing: {src}"
    message = f"{primary_error} | fallback copy/delete failed: {copy_delete_error}"
    return False, dest, message


def delete_file_safe(
    path: Path,
    dry_run: bool = False,
    retry_attempts: int = 5,
    retry_delay_seconds: float = 0.25,
) -> Tuple[bool, Optional[str]]:
    if dry_run:
        return True, None
    delete_error = _run_with_retry(
        lambda: path.unlink(missing_ok=True),
        retry_attempts=retry_attempts,
        retry_delay_seconds=retry_delay_seconds,
    )
    if delete_error is None:
        return True, None
    return False, str(delete_error)


HEADER_NAME_MAP = {
    "from": "from",
    "to": "to",
    "subject": "subject",
    "cc": "cc",
    "bcc": "bcc",
    "received": "received",
}


def _match_header_line(line: str) -> Optional[Tuple[str, str]]:
    line = line.rstrip("\r\n")
    patterns = (
        r"^([A-Za-z][A-Za-z ]{1,20}):\s*(.*)$",
        r"^\*\*([A-Za-z][A-Za-z ]{1,20})\*\*:\s*(.*)$",
    )
    for pattern in patterns:
        m = re.match(pattern, line)
        if m:
            return m.group(1).strip().lower(), m.group(2).strip()
    return None


def parse_email_metadata(file_path: Path, body_chars: int = 4000) -> Dict[str, str]:
    meta = {
        "from": "",
        "to": "",
        "subject": "",
        "cc": "",
        "bcc": "",
        "received": "",
        "body": "",
    }

    try:
        raw = file_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return meta

    body_start = raw.find("[\\] BODY [\\]")
    if body_start != -1:
        body = raw[body_start:]
    else:
        body = raw
    meta["body"] = body[:body_chars]

    for line in raw.splitlines():
        matched = _match_header_line(line)
        if not matched:
            continue
        key_raw, value = matched
        key = HEADER_NAME_MAP.get(key_raw)
        if key and not meta[key]:
            meta[key] = value

    if not meta["subject"]:
        meta["subject"] = file_path.stem

    return meta


EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)


def _strip_display_names(text: str) -> str:
    if "<" not in text:
        return text
    out: list[str] = []
    pos = 0
    for match in re.finditer("<", text):
        end = match.start()
        if end < pos:
            continue
        segment = text[pos:end]
        trimmed = segment.rstrip()
        if trimmed.endswith('"'):
            quote = trimmed.rfind('"', 0, len(trimmed) - 1)
            start = pos + (quote if quote != -1 else 0)
        else:
            start = pos + max(segment.rfind(char) for char in ',;>"') + 1
        out.append(text[pos:start])
        pos = end
    out.append(text[pos:])
    return "".join(out)


def extract_addresses(text: str) -> List[str]:
    if not text:
        return []
    return [m.group(0).lower() for m in EMAIL_RE.finditer(_strip_display_names(text))]


def any_address_match(values: Sequence[str], addresses: Sequence[str]) -> bool:
    wanted = {addr.lower() for addr in addresses}
    for value in values:
        for found in extract_addresses(value):
            if found in wanted:
                return True
    return False


def _domain_matches(email: str, domain: str) -> bool:
    domain = domain.lower().lstrip("@")
    parts = email.rsplit("@", 1)
    if len(parts) != 2:
        return False
    host = parts[1].lower()
    return host == domain or host.endswith("." + domain)


def any_domain_match(values: Sequence[str], domains: Sequence[str]) -> bool:
    normalised_domains = [d.lower().lstrip("@") for d in domains]
    for value in values:
        extracted = extract_addresses(value)
        for email in extracted:
            if any(_domain_matches(email, domain) for domain in normalised_domains):
                return True
    return False


_CHAMBERS_NAMED_RE = re.compile(r"chambers", re.IGNORECASE)


def any_chambers_domain_match(values: Sequence[str]) -> bool:
    if any_domain_match(values, CHAMBERS_DOMAINS):
        return True
    for value in values:
        for email in extract_addresses(value):
            labels = email.rsplit("@", 1)[-1].lower().split(".")
            if any(_CHAMBERS_NAMED_RE.search(label) for label in labels[:-1]) and "chamber-of-commerce" not in email.lower():
                return True
    return False


def is_filing_statement_of_service(meta: Dict[str, str]) -> bool:
    subject_body = " ".join((meta.get("subject", ""), meta.get("body", "")))
    if not FILING_STATEMENT_OF_SERVICE_RE.search(subject_body):
        return False
    fields = [
        meta.get("from", ""),
        meta.get("to", ""),
        meta.get("cc", ""),
        meta.get("bcc", ""),
    ]
    return any_domain_match(fields, COURT_DOMAINS)


def is_process_server_multi_client_statement(meta: Dict[str, str]) -> bool:
    subject = meta.get("subject", "")
    if not PROCESS_SERVER_MULTI_STATEMENT_RE.search(subject):
        return False
    haystack = " ".join(
        (
            subject,
            meta.get("body", ""),
            meta.get("from", ""),
        )
    )
    return bool(PROCESS_SERVER_SUPPORT_RE.search(haystack))


_EMAIL_ADDRESS_TEXT_RE = re.compile(r"[\w.+'-]+@[\w.-]+")
_FIRM_NAME_RE = re.compile(r"example\s+family\s+law(?:\s*[-\u2013\u2014]\s*|\s+)?solicitors?", re.IGNORECASE)


def text_without_firm_identity(*parts: str) -> str:
    return _FIRM_NAME_RE.sub(" ", _EMAIL_ADDRESS_TEXT_RE.sub(" ", " ".join(part for part in parts if part)))


def is_client_solicitor_transfer(meta: Dict[str, str]) -> bool:
    if ".gov.uk" in meta.get("from", "").lower():
        return False
    haystack = text_without_firm_identity(meta.get("subject", ""), meta.get("body", ""))
    return bool(CLIENT_SOLICITOR_TRANSFER_RE.search(haystack))


def is_opponent_counsel_context(meta: Dict[str, str]) -> bool:
    haystack = " ".join(
        (
            meta.get("subject", ""),
            meta.get("body", ""),
            meta.get("from", ""),
            meta.get("to", ""),
            meta.get("cc", ""),
        )
    )
    return bool(OPPONENT_COUNSEL_CONTEXT_RE.search(haystack))


def is_hospital_correspondence(meta: Dict[str, str]) -> bool:
    fields = [
        meta.get("from", ""),
        meta.get("to", ""),
        meta.get("cc", ""),
        meta.get("bcc", ""),
    ]
    return any_domain_match(fields, HOSPITAL_DOMAINS) or any_source_keyword_match(fields, HOSPITAL_SOURCE_KEYWORDS)


CHAMBERS_EVENT_SUBJECT_RE = re.compile(
    r"\b(?:brunch|lunch|breakfast|dinner|drinks|reception|invitation|you(?:'re| are) invited|seminar|webinar|cpd|"
    r"newsletter|join us|rsvp|save the date|networking|open day|masterclass|conference call for members|podcast)\b",
    re.IGNORECASE,
)
CHAMBERS_EVENT_BODY_RE = re.compile(r"\b(?:rsvp|join us|unsubscribe|view (?:this )?(?:email )?in (?:your )?browser|manage your preferences)\b", re.IGNORECASE)
CHAMBERS_MATTER_WORK_RE = re.compile(
    r"\b(?:brief|instructions?|instructed|fee note|invoice|attendance note|skeleton argument|position statement|bundle|"
    r"our client|your client|the client|opinion|advice on)\b",
    re.IGNORECASE,
)
_REPLY_PREFIX_RE = re.compile(r"^\s*(?:re|fw|fwd)\s*:", re.IGNORECASE)


def is_chambers_event_marketing(meta: Dict[str, str]) -> bool:
    subject = meta.get("subject", "")
    body = meta.get("body", "")
    if _REPLY_PREFIX_RE.match(subject):
        return False
    if has_client_case_signal(meta) or CHAMBERS_MATTER_WORK_RE.search(f"{subject} {body}"):
        return False
    return bool(CHAMBERS_EVENT_SUBJECT_RE.search(subject)) or bool(CHAMBERS_EVENT_BODY_RE.search(body))


def is_junk_subject(subject: str) -> bool:
    lower_subject = subject.lower()
    if any(pattern in lower_subject for pattern in JUNK_SUBJECT_PATTERNS):
        return True
    return any(hint in lower_subject for hint in MARKETING_HINTS)


def is_legal_aid(meta: Dict[str, str]) -> bool:
    haystack = " ".join(
        (
            meta.get("subject", ""),
            meta.get("body", ""),
            meta.get("from", ""),
        )
    ).lower()
    return any(pattern in haystack for pattern in LEGAL_AID_PATTERNS)


LEGAL_AID_APPLICATION_RE = re.compile(
    r"\b(?:legal\s+aid\s+(?:application|form|forms|means)|application\s+for\s+legal\s+aid|laa\s+(?:application|form|forms)"
    r"|ccms\s+application|cw\s?[12]\b|means\s+(?:form|assessment|test)(?:\s+form)?)",
    re.IGNORECASE,
)
LEGAL_AID_APPLICATION_SENT_RE = re.compile(
    r"\b(?:completed|complete|filled\s+(?:in|out)|signed|attached|attaching|enclosed|please\s+find|here\s+(?:is|are)|i\s+have\s+(?:sent|completed|filled))\b",
    re.IGNORECASE,
)


def is_legal_aid_application(meta: Dict[str, str], attachment_names: Sequence[str] = (), has_attachments: bool = False) -> bool:
    if any(LEGAL_AID_APPLICATION_RE.search(str(name or "")) for name in attachment_names):
        return True
    if not has_attachments and not attachment_names:
        return False
    text = " ".join((meta.get("subject", ""), meta.get("body", "")))
    return bool(LEGAL_AID_APPLICATION_RE.search(text) and LEGAL_AID_APPLICATION_SENT_RE.search(text))


def message_is_client_legal_aid_application(message: Dict[str, Any], meta: Dict[str, str]) -> bool:
    if is_firm_sent(message):
        return False
    files = message.get("_attachment_files")
    names = [str(f.get("name") or "") for f in files if isinstance(f, dict)] if isinstance(files, list) else []
    return is_legal_aid_application(meta, names, bool(message.get("hasAttachments")))


def is_auto_reply(subject: str) -> bool:
    lower = subject.lower()
    return any(pattern in lower for pattern in AUTO_REPLY_PATTERNS)


_AUTOMATIC_SUBJECT_RE = re.compile(
    r"^\s*(?:(?:automatic\s+(?:reply|response)|auto[\s-]{0,3}(?:reply|response)|autoreply|auto)\s*(?::|$)"
    r"|out\s+of\s+(?:the\s+)?office(?:\s*$|\s*[:\-\u2013(]|\s+(?:auto|reply|re:|message|notification)))",
    re.IGNORECASE,
)
_AUTOMATIC_HEADER_NAMES = ("x-autoreply", "x-autorespond", "x-autoresponder", "x-autoreply-from")
_AUTOMATIC_MESSAGE_CLASSES = (".rules.ooftemplate", ".rules.replytemplate")
MESSAGE_CLASS_PROPERTY = "String 0x001A"


def automatic_reply_reasons(message: Dict[str, Any]) -> List[str]:
    reasons: List[str] = []
    headers: Dict[str, str] = {}
    for row in message.get("internetMessageHeaders") or []:
        if isinstance(row, dict) and str(row.get("name") or "").strip():
            headers.setdefault(str(row["name"]).strip().lower(), str(row.get("value") or "").strip().lower())
    if headers.get("auto-submitted", "").startswith("auto-replied"):
        reasons.append("header_auto_submitted_auto_replied")
    if any(headers.get(name, "") not in ("", "no", "false", "0") for name in _AUTOMATIC_HEADER_NAMES):
        reasons.append("header_x_autoreply")
    if headers.get("precedence", "").replace("-", "_") == "auto_reply":
        reasons.append("header_precedence_auto_reply")
    for row in message.get("singleValueExtendedProperties") or []:
        if not isinstance(row, dict) or str(row.get("id") or "").strip().lower() not in ("string 0x1a", "string 0x001a"):
            continue
        if any(marker in str(row.get("value") or "").lower() for marker in _AUTOMATIC_MESSAGE_CLASSES):
            reasons.append("message_class_automatic_reply")
    if _AUTOMATIC_SUBJECT_RE.search(str(message.get("subject") or "")):
        reasons.append("subject_prefix")
    return reasons


def is_automatic_reply(message: Dict[str, Any]) -> bool:
    return bool(automatic_reply_reasons(message))



FIRM_MAIL_DOMAINS = ("example.org",)
FIRM_INTERNAL_ADDRESS = "internal-sender@example.org"
_LEGACY_DN_RE = re.compile(r"^/o=[^/]+/ou=", re.IGNORECASE)
_SENT_ITEMS_IDS: Dict[str, str] = {}


def is_exchange_legacy_dn(address: Any) -> bool:
    return bool(_LEGACY_DN_RE.match(str(address or "").strip()))


def is_firm_address(address: Any) -> bool:
    value = str(address or "").strip().lower()
    if is_exchange_legacy_dn(value):
        return True
    return any(value.endswith("@" + domain) for domain in FIRM_MAIL_DOMAINS)


def firm_readable_address(address: Any) -> str:
    return FIRM_INTERNAL_ADDRESS if is_exchange_legacy_dn(address) else str(address or "")


def message_sender_addresses(message: Dict[str, Any]) -> List[str]:
    out = []
    for field in ("from", "sender"):
        row = message.get(field)
        email = row.get("emailAddress") if isinstance(row, dict) else None
        address = str((email or {}).get("address") or "").strip() if isinstance(email, dict) else ""
        if address:
            out.append(address)
    return out


def sent_items_folder_id(client: Any) -> str:
    key = str(getattr(client, "mailbox_upn", "") or "")
    if key not in _SENT_ITEMS_IDS:
        try:
            row = client.graph("GET", client.mailbox_path("/mailFolders/sentitems"), params={"$select": "id"})
            found = str((row or {}).get("id") or "")
        except Exception:
            return ""
        if not found:
            return ""
        _SENT_ITEMS_IDS[key] = found
    return _SENT_ITEMS_IDS[key]


def is_firm_sent(message: Dict[str, Any], sent_folder_id: str = "") -> bool:
    if message.get("_firm_sent") is True:
        return True
    folder = str(message.get("parentFolderId") or "").strip()
    if sent_folder_id and folder and folder == sent_folder_id:
        return True
    return any(is_firm_address(address) for address in message_sender_addresses(message))


def is_delivery_failure(meta: Dict[str, str]) -> bool:
    haystack = " ".join(
        (
            meta.get("subject", ""),
            meta.get("body", ""),
            meta.get("from", ""),
            meta.get("to", ""),
            meta.get("cc", ""),
        )
    ).lower()
    return any(pattern in haystack for pattern in DELIVERY_FAILURE_PATTERNS)


def is_newsletter(subject: str) -> bool:
    lower = subject.lower()
    return any(pattern in lower for pattern in NEWSLETTER_PATTERNS)


def is_ccms_allocation(meta: Dict[str, str]) -> bool:
    subject = meta.get("subject", "").lower()
    return "ccms" in subject


_MASS_MAILER_PADDING_RE = re.compile("[\u034f\u200b\u200c\u200d\u2060\u00ad\ufeff]")
MASS_MAILER_PADDING_MIN = 20

COLD_OUTREACH_MARKERS = (
    "book a demo",
    "book a call",
    "schedule a demo",
    "free trial",
    "get started",
    "book your tickets",
    "register now",
    "early bird",
    "special offer",
    "limited time",
    "grow your business",
    "we help law firms",
)


def has_mass_mailer_padding(body: str) -> bool:
    return len(_MASS_MAILER_PADDING_RE.findall(body or "")) >= MASS_MAILER_PADDING_MIN


def is_cold_outreach(text: str) -> bool:
    lower = (text or "").lower()
    return sum(1 for marker in COLD_OUTREACH_MARKERS if marker in lower) >= 2


def is_unmatched_bulk_mail(meta: Dict[str, str]) -> bool:
    sender = meta.get("from", "").lower()
    if ".gov.uk" in sender:
        return False
    haystack = " ".join((meta.get("subject", ""), meta.get("body", ""))).lower()
    if any(pattern in haystack for pattern in CLIENT_CASE_SIGNAL_PATTERNS):
        return False
    body = meta.get("body", "").lower()
    sender_bulk = any(pattern in sender for pattern in BULK_SENDER_PATTERNS)
    body_bulk = any(marker in body for marker in BULK_BODY_MARKERS)
    return sender_bulk or body_bulk or has_mass_mailer_padding(meta.get("body", "")) or is_cold_outreach(haystack)


def is_generic_vendor_marketing(meta: Dict[str, str]) -> bool:
    haystack = " ".join(
        (
            meta.get("subject", ""),
            meta.get("body", ""),
            meta.get("from", ""),
            meta.get("to", ""),
            meta.get("cc", ""),
            meta.get("bcc", ""),
        )
    ).lower()
    if not any(pattern in haystack for pattern in GENERIC_VENDOR_MARKETING_PATTERNS):
        return False
    return not any(pattern in haystack for pattern in CLIENT_CASE_SIGNAL_PATTERNS)


def is_process_server(fields: Sequence[str], subject: str) -> bool:
    if any_domain_match(fields, PROCESS_SERVER_DOMAINS):
        return True
    return any_source_keyword_match(fields, PROCESS_SERVER_SOURCE_KEYWORDS)


def is_drug_test(fields: Sequence[str], subject: str) -> bool:
    if any_domain_match(fields, DRUG_TEST_DOMAINS):
        return True
    return any_source_keyword_match(fields, DRUG_TEST_SOURCE_KEYWORDS)


def is_gp(fields: Sequence[str], subject: str) -> bool:
    specific_domains = tuple(domain for domain in GP_DOMAINS if domain.lower().lstrip("@") not in GP_GENERIC_DOMAINS)
    if specific_domains and any_domain_match(fields, specific_domains):
        return True
    return any_source_keyword_match(fields, GP_SOURCE_KEYWORDS)


def is_school(fields: Sequence[str], subject: str) -> bool:
    if any_domain_match(fields, SCHOOL_DOMAINS):
        return True
    return any_source_keyword_match(fields, SCHOOL_SOURCE_KEYWORDS)


def is_contact_centre(fields: Sequence[str], subject: str, body: str = "") -> bool:
    return match_other_correspondence_route(fields, subject, body) == "Contact Centre"


def is_police(fields: Sequence[str]) -> bool:
    return any_domain_match(fields, POLICE_DOMAINS) or any_source_keyword_match(fields, POLICE_SOURCE_KEYWORDS)


def is_work_experience(meta: Dict[str, str]) -> bool:
    haystack = " ".join(
        (
            meta.get("subject", ""),
            meta.get("body", ""),
            meta.get("from", ""),
            meta.get("to", ""),
        )
    ).lower()
    if any(pattern in haystack for pattern in WORK_EXPERIENCE_EXCLUDE_PATTERNS):
        return False
    return any(pattern in haystack for pattern in WORK_EXPERIENCE_PATTERNS)


def has_client_case_signal(meta: Dict[str, str]) -> bool:
    haystack = " ".join(
        (
            meta.get("subject", ""),
            meta.get("body", ""),
            meta.get("from", ""),
            meta.get("to", ""),
            meta.get("cc", ""),
            meta.get("bcc", ""),
        )
    ).lower()
    if any(pattern in haystack for pattern in CLIENT_CASE_SIGNAL_PATTERNS):
        return True
    return CASE_REFERENCE_RE.search(haystack) is not None


def has_strong_case_signal(meta: Dict[str, str]) -> bool:
    haystack = " ".join(
        (
            meta.get("subject", ""),
            meta.get("body", ""),
            meta.get("from", ""),
            meta.get("to", ""),
            meta.get("cc", ""),
            meta.get("bcc", ""),
        )
    ).lower()
    if any(pattern in haystack for pattern in CLIENT_CASE_SIGNAL_PATTERNS if pattern not in WEAK_CASE_SIGNAL_PATTERNS):
        return True
    return CASE_REFERENCE_RE.search(haystack) is not None


FREEMAIL_DOMAINS = frozenset(
    {
        "aol.com", "btinternet.com", "gmail.com", "googlemail.com", "hotmail.co.uk", "hotmail.com",
        "icloud.com", "live.co.uk", "live.com", "me.com", "msn.com", "outlook.com", "outlook.co.uk",
        "pm.me", "proton.me", "protonmail.com", "sky.com", "talktalk.net", "virginmedia.com",
        "yahoo.co.uk", "yahoo.com", "ntlworld.com",
    }
)


def is_freemail_address(address: str) -> bool:
    return address.lower().rpartition("@")[2] in FREEMAIL_DOMAINS


def firm_is_addressed(meta: Dict[str, str]) -> bool:
    recipients = "; ".join(part for part in (meta.get("to", ""), meta.get("cc", ""), meta.get("bcc", "")) if part)
    return any(is_firm_address(address) for address in extract_addresses(recipients))


def firm_is_party(meta: Dict[str, str]) -> bool:
    return firm_is_addressed(meta) or any(is_firm_address(address) for address in extract_addresses(meta.get("from", "")))


def firm_to_single_freemail_recipient(meta: Dict[str, str]) -> bool:
    if not any(is_firm_address(address) for address in extract_addresses(meta.get("from", ""))):
        return False
    recipients = "; ".join(part for part in (meta.get("to", ""), meta.get("cc", ""), meta.get("bcc", "")) if part)
    addresses = set(extract_addresses(recipients))
    return len(addresses) == 1 and is_freemail_address(next(iter(addresses)))


OTHER_SIDE_SOLICITOR_RE = re.compile(
    r"\b(?:your|my)\s+client\b(?!\s+(?:care|file|account|portal|number|ref|reference|code|folder))", re.IGNORECASE
)


def is_other_side_solicitor_wording(meta: Dict[str, str]) -> bool:
    if any(is_firm_address(address) for address in extract_addresses(meta.get("from", ""))):
        return False
    body = meta.get("body", "")
    if has_mass_mailer_padding(body) or any(marker in body.lower() for marker in BULK_BODY_MARKERS):
        return False
    return bool(OTHER_SIDE_SOLICITOR_RE.search(f"{meta.get('subject', '')} {body}"))


HMCTS_SYSTEM_SENDER_RE = re.compile(
    r"^(?:c100\.apply\.to\.court|family\.private\.law|family\.public\.law|notice\.of\.change\.service)[\w.-]*"
    r"@(?:[\w-]+\.)*notifications\.service\.gov\.uk$",
    re.IGNORECASE,
)


def is_hmcts_system_confirmation(meta: Dict[str, str]) -> bool:
    return any(HMCTS_SYSTEM_SENDER_RE.match(address) for address in extract_addresses(meta.get("from", "")))


LAA_SERVICE_SENDER_RE = re.compile(
    r"^(?:[\w.+-]+@(?:[\w-]+\.)*legalservices\.gov\.uk"
    r"|apply\.for\.civil\.legal\.aid[\w.-]*@(?:[\w-]+\.)*notifications\.service\.gov\.uk)$",
    re.IGNORECASE,
)


def is_laa_service_sender(meta: Dict[str, str]) -> bool:
    return any(LAA_SERVICE_SENDER_RE.match(address) for address in extract_addresses(meta.get("from", "")))


_COURT_ACK_SUBJECT_RE = re.compile(
    r"^\s*(?:re:\s*)?(?:thank\s+you\s+for\s+(?:your\s+|contacting\s+)?(?:e-?mail|enquiry|correspondence|us)\b"
    r"|your\s+e-?mail\s+(?:has\s+been\s+)?(?:received|acknowledged)|acknowledg(?:e)?ment)",
    re.IGNORECASE,
)
_COURT_ACK_BODY_RE = re.compile(
    r"\b(?:we|the\s+court)\s+(?:will\s+)?aims?\s+to\s+(?:respond|reply)\b"
    r"|\bhas\s+been\s+received\s+by\s+the\s+court\b"
    r"|\be-?mail\s+accounts?\s+are\s+checked\b"
    r"|\bdo\s+not\s+send\s+the\s+same\s+e-?mail\b"
    r"|\bthis\s+is\s+an\s+automat(?:ic|ed)\b"
    r"|\bautomatically\s+generated\b",
    re.IGNORECASE,
)


def is_court_automatic_acknowledgement(message: Dict[str, Any], meta: Dict[str, str]) -> bool:
    if message.get("hasAttachments"):
        return False
    if not any_domain_match([meta.get("from", "")], COURT_DOMAINS):
        return False
    return bool(_COURT_ACK_SUBJECT_RE.match(meta.get("subject", "")) and _COURT_ACK_BODY_RE.search(meta.get("body", "")))
