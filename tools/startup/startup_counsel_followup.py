#!/usr/bin/env python3

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import sys

_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from counsel.omni_list import load_omni_list
from env_bootstrap import load_repo_secrets
from graph_mail_safe_ops import GraphClient, _must, _prepare_draft_body, post_draft_payload
from hearing_calendar.hearing_notice_utils import (
    extract_hearing_stage,
    extract_hearing_type,
    extract_pdf_text,
    find_hearing_notice_pdf,
    parse_hearing_notice_text,
    resolve_rootless_live_folder,
)
from startup import startup_router_helpers as ROUTER
import firm_pack

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_STATE_PATH = REPO_ROOT / "telemetry" / "counsel-followup-state.json"
DEFAULT_TEMPLATE_PATH = firm_pack.path("templates", "Email Templates", "request-for-counsel.eml")
EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)
CASE_NO_RE = re.compile(r"\b[A-Z]{1,3}\d{2}[A-Z]\d{5}\b", re.IGNORECASE)
HEARING_RE = re.compile(
    r"hearing(?:\s+on)?\s+(\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+\s+\d{4})(?:\s+at\s+([0-9:. -]{3,12}\s*(?:AM|PM|am|pm)?))?",
    re.IGNORECASE,
)
WHITESPACE_RE = re.compile(r"\s+")
MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}
_MATTER_ID_CACHE: Dict[str, str] = {}
MAIL_ENV_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("GRAPH_TENANT_ID",),
    ("GRAPH_MAILBOX_UPN",),
    ("GRAPH_MAIL_CLIENT_ID", "GRAPH_CLIENT_ID"),
    ("GRAPH_MAIL_CLIENT_SECRET", "GRAPH_CLIENT_SECRET"),
)


def _env_group_present(group: Sequence[str]) -> bool:
    return any(os.getenv(key, "").strip() for key in group)


def bootstrap_runtime_env() -> List[str]:

    if all(_env_group_present(group) for group in MAIL_ENV_GROUPS):
        return []
    return load_repo_secrets(repo_root=REPO_ROOT, required_keys=())


def parse_args() -> argparse.Namespace:
    bootstrap_runtime_env()
    parser = argparse.ArgumentParser(description="Create counsel fallback drafts from Graph startup status.")
    parser.add_argument("--report-json", required=True)
    parser.add_argument("--repo-root", default=str(REPO_ROOT))
    parser.add_argument("--state-path", default=str(DEFAULT_STATE_PATH))
    parser.add_argument("--template-path", default=str(DEFAULT_TEMPLATE_PATH))
    parser.add_argument("--tenant-id", default=os.getenv("GRAPH_TENANT_ID", ""))
    parser.add_argument("--client-id", default=os.getenv("GRAPH_MAIL_CLIENT_ID", os.getenv("GRAPH_CLIENT_ID", "")))
    parser.add_argument("--client-secret", default=os.getenv("GRAPH_MAIL_CLIENT_SECRET", os.getenv("GRAPH_CLIENT_SECRET", "")))
    parser.add_argument("--mailbox-upn", default=os.getenv("GRAPH_MAILBOX_UPN", ""))
    parser.add_argument("--allow-write", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Preview only and do not write state.")
    parser.add_argument("--max-retries", type=int, default=5)
    parser.add_argument("--retry-base-seconds", type=float, default=0.8)
    return parser.parse_args()


def read_json(path: Path, fallback: Any) -> Any:
    if not path.exists():
        return fallback
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return fallback


def write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    from atomic_json import atomic_write_json
    atomic_write_json(path, payload)


def normalise_space(value: str) -> str:
    return WHITESPACE_RE.sub(" ", str(value or "").strip())


def normalise_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _client_report_paths(rows: Sequence[Dict[str, Any]], client_name: str) -> List[str]:
    paths: List[str] = []
    for row in rows:
        if str(row.get("client_match", "")).strip() != client_name:
            continue
        path = str(row.get("proposed_destination_folder", "")).strip()
        if path:
            paths.append(path)
    return list(dict.fromkeys(paths))


def _matter_id_for_client(client_name: str) -> str:
    key = normalise_name(client_name)
    if key in _MATTER_ID_CACHE:
        return _MATTER_ID_CACHE[key]
    result = ""
    try:
        import agwu

        rows = [
            m.row
            for m in agwu.resolve_client(client_name, limit=5, caller="startup_counsel_followup._matter_id_for_client").matches
            if "exact_search" in m.match_sources
        ]
        exact_rows = [
            row
            for row in rows
            if key
            and key
            in {
                normalise_name(str(row.get("client_name", ""))),
                normalise_name(str(row.get("matter_name", ""))),
            }
        ]
        for row in exact_rows or rows:
            matter_id = str(row.get("matter_id", "")).strip()
            if matter_id:
                result = matter_id
                break
    except Exception:
        result = ""
    _MATTER_ID_CACHE[key] = result
    return result


def background_casework_skip_reason(client_name: str, rows: Sequence[Dict[str, Any]]) -> str:
    from onboarding.pipeline import billed

    paths = _client_report_paths(rows, client_name)
    is_billed, why = billed.is_billed(_matter_id_for_client(client_name), *paths)
    return f"Matter is billed ({why})." if is_billed else ""


def extract_case_ref(*values: str) -> str:
    for value in values:
        match = CASE_NO_RE.search(str(value or ""))
        if match:
            return match.group(0).upper()
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return "[case ref to confirm]"


def extract_time_from_text(text: str) -> str:
    match = re.search(r"\bat\s+(\d{1,2}(?::\d{2})?\s*(?:AM|PM))\b", str(text or ""), re.IGNORECASE)
    return normalise_space(match.group(1)) if match else ""


def fill_template(template: str, mapping: Dict[str, str]) -> str:
    result = template
    for key, value in mapping.items():
        result = result.replace("{{" + key + "}}", value)
    return result


def extract_subject_and_html(template_path: Path) -> Tuple[str, str]:
    raw = template_path.read_text(encoding="utf-8")
    subject_match = re.search(r"^Subject:\s*(.+)$", raw, re.MULTILINE)
    html_match = re.search(r'Content-Type: text/html; charset="utf-8"\s*(.*?)\s*--_000_TEMPLATE_BOUNDARY_--', raw, re.DOTALL)
    if not subject_match or not html_match:
        raise RuntimeError(f"Could not parse counsel template: {template_path}")
    return subject_match.group(1).strip(), html_match.group(1).strip()


def parse_date_token(token: str) -> Optional[dt.date]:
    text = normalise_space(token)
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text, flags=re.IGNORECASE)
    m = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})$", text)
    if m:
        day = int(m.group(1))
        month = int(m.group(2))
        year = int(m.group(3))
        if year < 100:
            year += 2000
        try:
            return dt.date(year, month, day)
        except ValueError:
            return None
    m = re.match(r"^(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})$", text)
    if m:
        day = int(m.group(1))
        month = MONTHS.get(m.group(2).lower())
        year = int(m.group(3))
        if month is None:
            return None
        try:
            return dt.date(year, month, day)
        except ValueError:
            return None
    return None


def parse_hearing_from_text(text: str, fallback_date: str) -> Tuple[str, str]:
    match = HEARING_RE.search(text or "")
    if match:
        date_value = parse_date_token(match.group(1))
        hearing_date = date_value.strftime("%d %B %Y") if date_value else normalise_space(match.group(1))
        hearing_time = normalise_space(match.group(2) or "")
        return hearing_date or fallback_date, hearing_time
    fallback = parse_date_token(fallback_date)
    if fallback:
        return fallback.strftime("%d %B %Y"), ""
    return fallback_date, ""


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def best_court_match(courts: List[dict], court_name: str) -> Optional[dict]:
    target = normalise_name(court_name)
    if not target:
        return None
    for row in courts:
        if target in normalise_name(row.get("name", "")):
            return row
    for row in courts:
        location = normalise_name(row.get("location", ""))
        if location and location in target:
            return row
    target_tokens = {token for token in target.split() if len(token) >= 4}
    best = None
    best_score = 0
    for row in courts:
        candidate = f"{row.get('name', '')} {row.get('location', '')}"
        candidate_tokens = {token for token in normalise_name(candidate).split() if len(token) >= 4}
        score = len(target_tokens & candidate_tokens)
        if score > best_score:
            best = row
            best_score = score
    if best is not None and best_score > 0:
        return best
    if "london" in target:
        for row in courts:
            if "london" in normalise_name(row.get("location", "")):
                return row
    return None


def chamber_priority_rank(chamber: dict, matched_court: Optional[dict]) -> int:
    city = normalise_name(chamber.get("city", ""))
    court_location = normalise_name((matched_court or {}).get("location", ""))
    priority = str(chamber.get("priority", "")).strip().upper()
    if city == "london" and "london" in court_location:
        if priority == "PRIMARY":
            return 0
        if priority == "SECONDARY":
            return 1
        if priority == "CLUTCH":
            return 2
    if priority == "PRIMARY":
        return 3
    if priority == "SECONDARY":
        return 4
    if priority == "CLUTCH":
        return 5
    return 9


def choose_next_chambers(court_name: str, attempted: Sequence[str], resources_root: Path) -> Optional[dict]:
    courts_data = read_json(resources_root / "courts-data.json", {"courts": []})
    chambers_data = load_omni_list() or {"chambers": []}
    courts = courts_data.get("courts", [])
    chambers = chambers_data.get("chambers", [])
    if not courts or not chambers:
        return None
    matched_court = best_court_match(courts, court_name)
    if not matched_court:
        return None
    attempted_set = {item.lower() for item in attempted}
    ranked: List[Tuple[float, dict]] = []
    for chamber in chambers:
        email = str(chamber.get("email", "")).strip().lower()
        if not email:
            continue
        if bool(chamber.get("doNotUse")):
            continue
        dist = haversine_km(
            float(matched_court.get("lat", 0.0)),
            float(matched_court.get("lon", 0.0)),
            float(chamber.get("lat", 0.0)),
            float(chamber.get("lon", 0.0)),
        )
        ranked.append((chamber_priority_rank(chamber, matched_court), dist, chamber))
    ranked.sort(key=lambda item: (item[0], item[1]))
    for _, dist, chamber in ranked:
        email = str(chamber.get("email", "")).strip().lower()
        if email and email not in attempted_set:
            choice = dict(chamber)
            choice["distance_km"] = round(dist, 1)
            return choice
    return None


def court_location_detail(resources_root: Path, court_name: str) -> str:
    courts_data = read_json(resources_root / "courts-data.json", {"courts": []})
    courts = courts_data.get("courts", [])
    matched = best_court_match(courts, court_name)
    if not matched:
        return ""
    return str(matched.get("location", "")).strip()


def _case_name(client_full: str, respondent: str) -> str:
    from onboarding.pipeline import court_common

    return court_common.full_name_title(client_full, respondent)


def court_components(resources_root: Path, court_name: str) -> Tuple[str, str]:
    clean = str(court_name or "").strip()
    courts_data = read_json(resources_root / "courts-data.json", {"courts": []})
    courts = courts_data.get("courts", [])
    matched = best_court_match(courts, clean)
    if not matched:
        return clean, ""
    return str(matched.get("name", "")).strip() or clean, str(matched.get("location", "")).strip()


def extract_summary_fields(summary_path: Optional[Path], fallback_client_name: str) -> Dict[str, str]:
    fields = {
        "case_no": "[case no to confirm]",
        "court": "[court to confirm]",
        "respondent": "[respondent to confirm]",
        "client_full": fallback_client_name,
    }
    if not summary_path or not summary_path.exists():
        return fields
    text = summary_path.read_text(encoding="utf-8", errors="ignore")
    patterns = {
        "case_no": (r"\|\s*\*\*Case No\*\*\s*\|\s*([^|\r\n]+)\|", r"\|\s*Case No\s*\|\s*([^|\r\n]+)\|"),
        "court": (r"\|\s*\*\*Court\*\*\s*\|\s*([^|\r\n]+)\|", r"\|\s*Court\s*\|\s*([^|\r\n]+)\|"),
        "respondent": (r"\|\s*\*\*Respondent\*\*\s*\|\s*([^|\r\n]+)\|", r"\|\s*Respondent\s*\|\s*([^|\r\n]+)\|"),
        "client_full": (r"\|\s*\*\*Client\*\*\s*\|\s*([^|\r\n]+)\|", r"\|\s*Client\s*\|\s*([^|\r\n]+)\|"),
    }
    for key, probes in patterns.items():
        for pattern in probes:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                fields[key] = match.group(1).strip()
                break
    if fields["case_no"].startswith("["):
        match = CASE_NO_RE.search(text)
        if match:
            fields["case_no"] = match.group(0).upper()
    return fields


def load_client_card_fields(repo_root: Path, client_name: str) -> Dict[str, str]:
    fields = {"respondent": "", "case_no": "", "matter": "", "live_folder": ""}
    if not client_name:
        return fields
    try:
        import agwu

        rows = [
            m.row
            for m in agwu.resolve_client(
                client_name, limit=1, caller="startup_counsel_followup.load_client_card_fields"
            ).matches
        ]
    except Exception:
        return fields
    if not rows:
        return fields
    row = rows[0]
    fields["matter"] = str(row.get("matter_name") or "").strip()
    fields["case_no"] = str(row.get("case_reference") or "").strip()
    fields["live_folder"] = str(row.get("live_matter_folder") or "").strip()
    for part in str(row.get("party_summary") or "").split("|"):
        part = part.strip()
        if part.lower().startswith("respondent:"):
            fields["respondent"] = part.split(":", 1)[1].strip()
            break
    return fields


def load_hearing_notice_details(card_fields: Dict[str, str], case_ref: str) -> Dict[str, Any]:
    one_drive_root = ROUTER.resolve_onedrive_root("")
    live_folder = resolve_rootless_live_folder(one_drive_root, card_fields.get("live_folder", ""))
    pdf_path = find_hearing_notice_pdf(live_folder, case_ref)
    if pdf_path is None:
        return {}
    notice_text = extract_pdf_text(pdf_path)
    if not notice_text.strip():
        return {}
    details = parse_hearing_notice_text(notice_text)
    details["pdf_path"] = str(pdf_path)
    return details


def latest_court_row(rows: Sequence[Dict[str, Any]], client_name: str) -> Optional[Dict[str, Any]]:
    candidates = [
        row
        for row in rows
        if str(row.get("client_match", "")).strip() == client_name and str(row.get("category", "")).strip() == "Court"
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda row: str(row.get("received_utc", "")), reverse=True)
    return candidates[0]


def recipient_rows(addresses: Sequence[str]) -> List[Dict[str, Dict[str, str]]]:
    return [{"emailAddress": {"address": addr.strip()}} for addr in addresses if addr.strip()]


def extract_attempted_emails(rows: Sequence[Dict[str, Any]], client_name: str) -> List[str]:
    attempted: List[str] = []
    for row in rows:
        if str(row.get("client_match", "")).strip() != client_name:
            continue
        if str(row.get("category", "")).strip() != "Counsel":
            continue
        if str(row.get("source_folder", "")).strip().lower() != "sentitems":
            continue
        subject = str(row.get("subject", "")).lower()
        if "request for counsel" not in subject:
            continue
        for field in (row.get("to", ""), row.get("cc", "")):
            attempted.extend(m.group(0).lower() for m in EMAIL_RE.finditer(str(field or "")))
    return sorted(set(attempted))


def build_draft_body(mapping: Dict[str, str], template_path: Path) -> Tuple[str, str]:
    subject_template, html_template = extract_subject_and_html(template_path)
    subject = fill_template(subject_template, mapping)
    body = fill_template(html_template, mapping)
    return subject, body


def create_draft(graph: GraphClient, to_email: str, subject: str, body_html: str) -> Dict[str, Any]:
    payload = post_draft_payload(
        graph,
        {
            "subject": subject,
            "body": {"contentType": "HTML", "content": _prepare_draft_body(body_html, "HTML")},
            "toRecipients": recipient_rows([to_email]),
            "isDraft": True,
            "categories": ["AI DRAFTED"],
        },
    )
    return {
        "id": str(payload.get("id", "")).strip(),
        "web_link": str(payload.get("webLink", "")).strip(),
        "subject": subject,
    }


def main() -> int:
    args = parse_args()
    repo_root = Path(args.repo_root)
    report = read_json(Path(args.report_json), {})
    state_path = Path(args.state_path)
    template_path = Path(args.template_path)
    state = read_json(state_path, {"keys": []})
    keys = set(state.get("keys", [])) if isinstance(state, dict) else set()

    clients, _, _ = ROUTER.build_client_index(Path("/__disabled_local_matter_index__"))
    client_by_name = {client.name: client for client in clients}
    rows = [row for row in report.get("rows", []) if isinstance(row, dict)]
    statuses = [row for row in report.get("client_statuses", []) if isinstance(row, dict)]
    resources_root = repo_root / "context"

    graph = None
    if args.allow_write and not args.dry_run:
        graph = GraphClient(
            tenant_id=_must(args.tenant_id, "GRAPH_TENANT_ID / --tenant-id"),
            client_id=_must(args.client_id, "GRAPH_MAIL_CLIENT_ID or GRAPH_CLIENT_ID / --client-id"),
            client_secret=_must(args.client_secret, "GRAPH_MAIL_CLIENT_SECRET or GRAPH_CLIENT_SECRET / --client-secret"),
            mailbox_upn=_must(args.mailbox_upn, "GRAPH_MAILBOX_UPN / --mailbox-upn"),
            max_retries=max(0, int(args.max_retries)),
            retry_base_seconds=max(0.1, float(args.retry_base_seconds)),
        )

    output: Dict[str, Any] = {
        "created": [],
        "skipped": [],
        "errors": [],
        "files_read": [str(template_path), str(args.report_json)],
        "files_written": [] if args.dry_run else [str(state_path)],
    }

    for status in statuses:
        flags = [str(item) for item in status.get("attention_flags", [])]
        changed_fields = {str(item) for item in status.get("changed_fields", [])}
        reason = ""
        if "Urgent counsel request unanswered; draft next chambers" in flags:
            reason = "NO_REPLY"
        elif "Counsel rejected; draft next chambers" in flags:
            reason = "REJECTED"
        elif "next_hearing" in changed_fields and str(status.get("next_hearing", "")).strip():
            reason = "NEW_HEARING"
        else:
            continue

        client_name = str(status.get("client", "")).strip()
        client = client_by_name.get(client_name)
        if client is None:
            output["skipped"].append({"client": client_name, "reason": "No client index match."})
            continue
        skip_reason = background_casework_skip_reason(client_name, rows)
        if skip_reason:
            output["skipped"].append({"client": client_name, "reason": skip_reason})
            continue

        request_utc = str(status.get("last_counsel_request_utc", "")).strip() or str(status.get("status_last_changed_utc", "")).strip()
        dedupe_key = f"{normalise_name(client_name)}|{request_utc}|{str(status.get('next_hearing', '')).strip()}|{reason}"
        if dedupe_key in keys:
            output["skipped"].append({"client": client_name, "reason": f"Draft already created for {reason}."})
            continue

        attempted = extract_attempted_emails(rows, client_name)
        if reason == "NEW_HEARING" and attempted:
            output["skipped"].append({"client": client_name, "reason": "Counsel request already sent for this matter."})
            continue
        summary = extract_summary_fields(getattr(client, "summary_path", None), client_name)
        card_fields = load_client_card_fields(repo_root, client_name)
        if summary["respondent"].startswith("[") and card_fields["respondent"]:
            summary["respondent"] = card_fields["respondent"]
        if summary["case_no"].startswith("[") and card_fields["case_no"]:
            summary["case_no"] = card_fields["case_no"]
        if summary["court"].startswith("["):
            court_row = latest_court_row(rows, client_name)
            if court_row and str(court_row.get("from", "")).strip():
                summary["court"] = str(court_row.get("from", "")).split("<", 1)[0].strip()
        chamber = choose_next_chambers(summary["court"], attempted, resources_root)
        if chamber is None:
            output["skipped"].append({"client": client_name, "reason": "No next chambers match found."})
            continue

        hearing_source = str(status.get("last_counsel_request_subject", "")).strip() or str(status.get("last_email_subject", "")).strip()
        hearing_date, hearing_time = parse_hearing_from_text(hearing_source, str(status.get("next_hearing", "")).strip())
        if not hearing_time:
            hearing_time = extract_time_from_text(hearing_source)
        case_ref = extract_case_ref(hearing_source, summary["case_no"])
        notice_details = load_hearing_notice_details(card_fields, case_ref)
        hearing_heading, hearing_sentence = extract_hearing_type(
            str(notice_details.get("hearing_heading", "")),
            hearing_source,
            str(summary.get("matter", "")),
            str(card_fields.get("matter", "")),
        )
        hearing_stage = extract_hearing_stage(
            str(notice_details.get("hearing_stage", "")),
            str(notice_details.get("hearing_heading", "")),
            hearing_source,
            str(summary.get("matter", "")),
            str(card_fields.get("matter", "")),
        )
        court_name, court_address = court_components(resources_root, summary["court"])
        if str(notice_details.get("court_name", "")).strip():
            court_name = str(notice_details.get("court_name", "")).strip()
        if str(notice_details.get("court_address", "")).strip():
            court_address = str(notice_details.get("court_address", "")).strip()
        mapping = {
            "CHAMBERS_EMAIL": str(chamber.get("email", "")).strip(),
            "CASE_REF": case_ref,
            "HEARING_DATE": hearing_date or str(status.get("next_hearing", "")).strip() or "[hearing date to confirm]",
            "HEARING_TIME": hearing_time or "[time to confirm]",
            "CASE_NAME": _case_name(summary["client_full"], summary["respondent"]),
            "DATE": dt.datetime.now(dt.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000"),
            "CLIENT_NAME": summary["client_full"],
            "HEARING_TYPE": hearing_heading,
            "HEARING_LABEL": hearing_heading,
            "HEARING_TYPE_NAME": hearing_sentence,
            "HEARING_STAGE": hearing_stage,
            "COURT_NAME": court_name or summary["court"],
            "COURT_ADDRESS": court_address or court_location_detail(resources_root, summary["court"]) or "[address to confirm]",
            "DURATION": str(int(notice_details.get("duration_minutes", 0) or 60)),
        }
        subject, body_html = build_draft_body(mapping, template_path)

        item = {
            "client": client_name,
            "reason": reason,
            "to": str(chamber.get("email", "")).strip(),
            "chambers": str(chamber.get("name", "")).strip(),
            "subject": subject,
            "distance_km": chamber.get("distance_km"),
            "hearing_type": hearing_heading,
            "court_name": mapping["COURT_NAME"],
            "court_address": mapping["COURT_ADDRESS"],
        }
        if str(notice_details.get("pdf_path", "")).strip():
            output["files_read"].append(str(notice_details["pdf_path"]))
        if graph is None:
            output["created"].append({**item, "mode": "preview"})
            continue
        try:
            draft = create_draft(graph, item["to"], subject, body_html)
        except Exception as exc:
            output["errors"].append({"client": client_name, "reason": reason, "error": str(exc)})
            continue
        output["created"].append({**item, **draft, "mode": "draft"})
        keys.add(dedupe_key)

    if not args.dry_run:
        write_json(state_path, {"keys": sorted(keys), "updated_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")})
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
