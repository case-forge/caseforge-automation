from __future__ import annotations

import difflib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

DEFAULT_DAYS = 45
NAME_SEARCH_DAYS = 120
REFERRALPARTNER_SENDER = "support@referrer.example"
MISSED_STATUSES = frozenset({"thin-referral", "extract-failed", "name-extract-failed", "insert-failed", "pdf-extract-failed", "dry-run"})
_MAX_PICK = 10

_intake = None


class MissedReferralError(ValueError):
    pass


def _intake_module():
    global _intake
    if _intake is None:
        path = TOOLS_DIR / "onboarding" / "referralpartner-intake-check.py"
        spec = importlib.util.spec_from_file_location("referralpartner_intake_check", path)
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(module)
        _intake = module
    return _intake


def _graph() -> tuple[Any, str, str]:
    dv = _intake_module()
    dv._bootstrap_caseforge_env()
    tenant = os.getenv("GRAPH_TENANT_ID", "").strip()
    client_id = (os.getenv("GRAPH_MAIL_CLIENT_ID") or os.getenv("GRAPH_CLIENT_ID") or os.getenv("GRAPH_OBSERVER_CLIENT_ID") or "").strip()
    secret = (os.getenv("GRAPH_MAIL_CLIENT_SECRET") or os.getenv("GRAPH_CLIENT_SECRET") or os.getenv("GRAPH_OBSERVER_CLIENT_SECRET") or "").strip()
    upn = os.getenv("GRAPH_MAILBOX_UPN", "").strip()
    if not (tenant and client_id and secret and upn):
        raise MissedReferralError("The mailbox could not be reached from here, so no referral could be looked for.")
    return dv, dv._graph_token(tenant, client_id, secret), upn


def _tokens(name: str) -> list[str]:
    return [t for t in re.split(r"[^a-z]+", (name or "").lower()) if len(t) >= 2]


def name_matches(typed: str, subject_name: str) -> bool:
    wanted, have = _tokens(typed), _tokens(subject_name)
    if not wanted or not have:
        return False
    return all(any(difflib.SequenceMatcher(None, w, h).ratio() >= 0.8 for h in have) for w in wanted)


def _similar_on_file(dv: Any, name: str) -> list[dict[str, str]]:
    if not name:
        return []
    try:
        import agwu

        matches = agwu.resolve_client(name, limit=5, caller="missed_referrals").matches
    except Exception:
        return []
    out: list[dict[str, str]] = []
    for m in matches:
        row = getattr(m, "row", None) or {}
        label = str(row.get("canonical_name") or row.get("client_name") or "").strip()
        if label and (name_matches(name, label) or name_matches(label, name)):
            out.append({"matter_id": str(row.get("matter_id") or ""), "name": label})
    return out


def _referral_messages(dv: Any, token: str, upn: str, days: int) -> list[dict[str, Any]]:
    import datetime as _dt

    since = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=days)).strftime("%Y-%m-%dT00:00:00Z")
    flt = urllib.parse.quote(f"from/emailAddress/address eq '{REFERRALPARTNER_SENDER}' and receivedDateTime ge {since}")
    url = (
        f"{dv.GRAPH_BASE}/users/{upn}/messages?$filter={flt}"
        "&$select=id,subject,receivedDateTime,hasAttachments,webLink&$top=100"
    )
    messages: list[dict[str, Any]] = []
    while url and len(messages) < 1500:
        data = dv._graph_get(token, url)
        messages.extend(data.get("value", []))
        url = data.get("@odata.nextLink")
    return [m for m in messages if dv._looks_like_new_referralpartner_referral(str(m.get("subject") or ""))]


def scan(name: str = "", *, days: int | None = None) -> list[dict[str, Any]]:
    dv, token, upn = _graph()
    typed = (name or "").strip()
    messages = _referral_messages(dv, token, upn, days or (NAME_SEARCH_DAYS if typed else DEFAULT_DAYS))
    last_status = dv._last_logged_status_by_message_id()
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in sorted(messages, key=lambda x: str(x.get("receivedDateTime") or "")):
        msg_id = str(m.get("id") or "")
        subject = str(m.get("subject") or "")
        who = dv._extract_name_from_subject(subject)
        if not who:
            continue
        status = last_status.get(msg_id, "")
        if typed:
            if not name_matches(typed, who):
                continue
        elif status and status not in MISSED_STATUSES:
            continue
        key = who.lower()
        if key in seen:
            continue
        seen.add(key)
        similar = _similar_on_file(dv, who)
        if not typed and similar:
            continue
        found.append({
            "message_id": msg_id,
            "name": who,
            "subject": subject,
            "received": str(m.get("receivedDateTime") or ""),
            "has_attachments": bool(m.get("hasAttachments")),
            "logged_as": status or "never read",
            "on_file": similar,
        })
    found.sort(key=lambda r: r["received"], reverse=True)
    return found


def create(message_ids: list[str], by: str) -> list[dict[str, Any]]:
    ids = [i for i in dict.fromkeys(str(x or "").strip() for x in message_ids) if i]
    if not ids:
        raise MissedReferralError("Pick at least one referral.")
    if len(ids) > _MAX_PICK:
        raise MissedReferralError(f"Pick at most {_MAX_PICK} at a time.")
    if not str(by or "").strip():
        raise MissedReferralError("Who is adding them is needed.")
    dv, token, upn = _graph()

    rows: list[dict[str, Any]] = []
    for msg_id in ids:
        try:
            meta = dv._graph_get(
                token,
                f"{dv.GRAPH_BASE}/users/{upn}/messages/{urllib.parse.quote(msg_id, safe='')}"
                "?$select=id,subject,receivedDateTime,hasAttachments,webLink,from",
            )
        except Exception as exc:
            raise MissedReferralError("One of the emails could not be opened. Search again and pick it from the list.") from exc
        sender = str(((meta.get("from") or {}).get("emailAddress") or {}).get("address") or "").lower()
        subject = str(meta.get("subject") or "")
        if sender != REFERRALPARTNER_SENDER or not dv._looks_like_new_referralpartner_referral(subject):
            raise MissedReferralError("That email is not a referrer referral, so no client was made from it.")
        rows.append({
            "category": "ReferralPartner",
            "message_id": msg_id,
            "subject": subject,
            "received_utc": str(meta.get("receivedDateTime") or ""),
            "has_attachments": bool(meta.get("hasAttachments")),
            "web_url": str(meta.get("webLink") or ""),
        })

    state = dv._load_state()
    state["processed_ids"] = sorted(set(state.get("processed_ids", [])) - set(ids))
    dv._save_state(state)
    log_start = dv.INTAKE_LOG.stat().st_size if dv.INTAKE_LOG.exists() else 0
    with tempfile.TemporaryDirectory(prefix="missed-referrals-") as tmp:
        report = Path(tmp) / "report.json"
        report.write_text(json.dumps({"rows": rows}), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(TOOLS_DIR / "onboarding" / "referralpartner-intake-check.py"), "--report-json", str(report)],
            cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=600, check=False,
        )
    results = _results_since(dv, log_start, ids)
    if proc.returncode != 0 and not results:
        raise MissedReferralError("The intake did not finish. Nothing was made; press Add missing client to try again.")
    return results


def _results_since(dv: Any, log_start: int, ids: list[str]) -> list[dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    if dv.INTAKE_LOG.exists():
        with dv.INTAKE_LOG.open("rb") as fh:
            fh.seek(log_start)
            for raw in fh:
                try:
                    row = json.loads(raw.decode("utf-8"))
                except ValueError:
                    continue
                if row.get("message_id") in ids:
                    latest[row["message_id"]] = row
    out = []
    for msg_id in ids:
        row = latest.get(msg_id)
        status = str((row or {}).get("status") or "not-run")
        out.append({
            "message_id": msg_id,
            "name": str((row or {}).get("name") or ""),
            "status": status,
            "matter_id": (row or {}).get("matter_id"),
            "made": status == "inserted",
            "message": _say(status),
        })
    return out


def _say(status: str) -> str:
    return {
        "inserted": "Client made. Case flow makes their folder and statement draft within about 15 minutes.",
        "already-in-sql": "Already a client on file, so nothing new was made.",
        "returning-client-review": "Already on file: marked for returning-client review.",
        "extract-failed": "The email could not be read this time. Try again.",
        "thin-referral": "The email has no client details in it, so nothing was made.",
        "insert-failed": "The client could not be saved. Nothing was made.",
    }.get(status, "Nothing was made. Check the email by hand.")
