#!/usr/bin/env python3

from __future__ import annotations

import argparse
import base64
import copy
import datetime as dt
import hashlib
import json
import os
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Protocol
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from documents import pdf_signature

SCHEMA = "caseforge.court-ws-signature.v1"
REPORT_NAME = "court-ws-signature.json"
STATE_NAME = "court-ws-signature-state.json"
LOOKBACK_HOURS = 72
STATE_KEEP_EXTRA_HOURS = 24
PAGE_SIZE = 50
MAX_MESSAGES = 300
COURT_DOMAINS = ("justice.gov.uk", "hmcts.net")
LONDON = ZoneInfo("Europe/London")

_STATEMENT_NAME_RE = re.compile(r"(?i)^ws\d*[.\-_ ]+(?P<surname>.+?)(?:[.\-_ ]*\(?\d*\)?)?\.pdf$")


class Mailbox(Protocol):
    def sent(self, since_iso: str) -> Iterable[dict[str, Any]]: ...

    def attachments(self, message_id: str) -> list[dict[str, Any]]: ...

    def attachment_bytes(self, message_id: str, attachment_id: str) -> bytes | None: ...


NO_BLOCK_REASON = "no_signing_block"


def court_domains() -> tuple[str, ...]:
    extra = tuple(d.strip().lower() for d in os.environ.get("CASEFORGE_COURT_EMAIL_DOMAINS", "").split(",") if d.strip())
    return COURT_DOMAINS + extra


def is_court_address(address: str) -> bool:
    domain = str(address or "").strip().lower().rpartition("@")[2]
    return bool(domain) and any(domain == d or domain.endswith("." + d) for d in court_domains())


def looks_like_statement(name: str) -> bool:
    lower = str(name or "").strip().lower()
    if not lower.endswith(".pdf"):
        return False
    return bool(re.match(r"ws\d*[.\-_ ]", lower)) or "witness statement" in lower or "witness-statement" in lower


def statement_surname(name: str) -> str:
    found = _STATEMENT_NAME_RE.match(str(name or "").strip())
    if not found:
        return ""
    surname = found.group("surname").strip(" .-_").lower().removesuffix(".pdf").strip(" .-_")
    return re.sub(r"[.\-_ ]*documenso(?:[.\-_ ]*\d+)?$", "", surname).strip(" .-_")


def _hash(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:12]


_NO_SURNAME = _hash("")


def _utc_z(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_z(value: str) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _recipients(message: dict[str, Any]) -> list[str]:
    out = []
    for field in ("toRecipients", "ccRecipients"):
        for recipient in message.get(field) or []:
            address = str((recipient.get("emailAddress") or {}).get("address") or "").strip().lower()
            if address:
                out.append(address)
    return out




class GraphMailbox:

    def __init__(self, client: Any) -> None:
        self.client = client

    def sent(self, since_iso: str) -> Iterable[dict[str, Any]]:
        url = self.client.mailbox_path("/mailFolders/sentitems/messages")
        params: dict[str, str] | None = {
            "$filter": f"sentDateTime ge {since_iso} and hasAttachments eq true",
            "$select": "id,internetMessageId,sentDateTime,conversationId,toRecipients,ccRecipients",
            "$orderby": "sentDateTime desc",
            "$top": str(PAGE_SIZE),
        }
        seen = 0
        while url and seen < MAX_MESSAGES:
            payload = self.client.graph("GET", url, params=params)
            for message in payload.get("value", []):
                seen += 1
                yield message
            url, params = str(payload.get("@odata.nextLink") or ""), None

    def attachments(self, message_id: str) -> list[dict[str, Any]]:
        path = self.client.mailbox_path(f"/messages/{urllib.parse.quote(message_id, safe='')}/attachments")
        return list(self.client.graph("GET", path, params={"$select": "id,name,size"}).get("value", []))

    def attachment_bytes(self, message_id: str, attachment_id: str) -> bytes | None:
        path = self.client.mailbox_path(
            f"/messages/{urllib.parse.quote(message_id, safe='')}/attachments/{urllib.parse.quote(attachment_id, safe='')}"
        )
        encoded = self.client.graph("GET", path).get("contentBytes")
        return base64.b64decode(encoded) if encoded else None


def graph_mailbox() -> GraphMailbox:
    import graph_mail_safe_ops as g

    g.bootstrap_runtime_env()

    def need(*names: str) -> str:
        for name in names:
            if os.environ.get(name, "").strip():
                return os.environ[name].strip()
        raise SystemExit(f"{names[0]} is not set")

    return GraphMailbox(
        g.GraphClient(
            tenant_id=need("GRAPH_TENANT_ID"),
            client_id=need("GRAPH_MAIL_CLIENT_ID", "GRAPH_CLIENT_ID"),
            client_secret=need("GRAPH_MAIL_CLIENT_SECRET", "GRAPH_CLIENT_SECRET"),
            mailbox_upn=need("GRAPH_MAILBOX_UPN"),
            max_retries=2,
            retry_base_seconds=1.0,
        )
    )




def matter_for_surname(surname: str) -> str:
    if not surname:
        return ""
    try:
        import clientdb_sql

        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT m.matter_id FROM dbo.matters m JOIN dbo.people p ON p.person_id = m.primary_person_id "
                "WHERE LOWER(p.name_last) = LOWER(?) AND m.closed_at IS NULL",
                surname,
            )
            rows = cur.fetchall()
        return str(rows[0][0]) if len(rows) == 1 else ""
    except Exception:
        return ""




def _read_statements(mailbox: Mailbox, message: dict[str, Any], matter_of: Callable[[str], str]) -> tuple[list[dict[str, Any]], int]:
    items: list[dict[str, Any]] = []
    failed = 0
    for attachment in mailbox.attachments(message["id"]):
        name = str(attachment.get("name") or "")
        if not looks_like_statement(name):
            continue
        surname = statement_surname(name)
        try:
            data = mailbox.attachment_bytes(message["id"], str(attachment["id"]))
        except Exception:
            data = None
        if data is None:
            failed += 1
            items.append({"surname": _hash(surname), "status": pdf_signature.UNVERIFIABLE, "reason": "not_fetched", "matter_id": ""})
            continue
        verdict = pdf_signature.assess(data)
        items.append(
            {
                "surname": _hash(surname),
                "status": verdict.status,
                "reason": verdict.reason,
                "matter_id": matter_of(surname) if verdict.status == pdf_signature.UNSIGNED else "",
            }
        )
    return items, failed


def _is_unsigned(item: dict[str, Any]) -> bool:
    return item["status"] == pdf_signature.UNSIGNED and item.get("reason") != NO_BLOCK_REASON


def _finding_id(key: str, index: int) -> str:
    return key if index == 0 else f"{key}-{index}"


def _still_open(key: str, entry: dict[str, Any], messages: dict[str, dict[str, Any]], dealt: Collection[str]) -> bool:
    return any(
        _is_unsigned(item) and _finding_id(key, index) not in dealt and not _resolved(entry, item, messages)
        for index, item in enumerate(entry.get("items", []))
    )


def _prune(state: dict[str, Any], *, now: dt.datetime, lookback_hours: int, dealt: Collection[str] = ()) -> None:
    oldest = now - dt.timedelta(hours=lookback_hours + STATE_KEEP_EXTRA_HOURS)
    messages = state.get("messages", {})
    state["messages"] = {
        key: entry for key, entry in messages.items()
        if (_parse_z(entry.get("sent_utc", "")) or now) >= oldest or _still_open(key, entry, messages, dealt)
    }


def _resolved(entry: dict[str, Any], item: dict[str, Any], messages: dict[str, dict[str, Any]]) -> bool:
    if item["surname"] == _NO_SURNAME:
        return False
    sent = _parse_z(entry.get("sent_utc", ""))
    for other in messages.values():
        other_sent = _parse_z(other.get("sent_utc", ""))
        if other is entry or not sent or not other_sent or other_sent <= sent:
            continue
        if not set(entry.get("courts", [])) & set(other.get("courts", [])):
            continue
        if any(o["surname"] == item["surname"] and o["status"] == pdf_signature.SIGNED for o in other.get("items", [])):
            return True
    return False


def alert_text(item: dict[str, Any], entry: dict[str, Any], key: str) -> str:
    sent = _parse_z(entry.get("sent_utc", ""))
    when = sent.astimezone(LONDON).strftime("%H:%M on %d/%m") if sent else "an unknown time"
    where = f"matter {item['matter_id']}" if item.get("matter_id") else f"a matter not matched (ref {key[:8]})"
    return (
        f"Unsigned witness statement emailed to a court: {where}, sent {when}. "
        "Send the court the signed copy now. The alert stays on until a signed copy is emailed to the same court, "
        "or someone presses Dealt with in the CRM because it went by post or the portal."
    )


def scan(
    mailbox: Mailbox,
    state: dict[str, Any],
    *,
    now: dt.datetime,
    lookback_hours: int = LOOKBACK_HOURS,
    matter_of: Callable[[str], str] = matter_for_surname,
    send_alert: Callable[[str], dict[str, Any]] | None = None,
    dealt: Collection[str] = (),
) -> tuple[dict[str, Any], dict[str, Any]]:
    state = copy.deepcopy({"messages": state.get("messages", {})})
    since = _utc_z(now - dt.timedelta(hours=lookback_hours))
    court_messages = 0
    fetch_failures = 0
    for message in mailbox.sent(since):
        recipients = _recipients(message)
        courts = sorted({r for r in recipients if is_court_address(r)})
        if not courts:
            continue
        court_messages += 1
        key = _hash(message.get("internetMessageId") or message["id"])
        if key in state["messages"]:
            continue
        items, failed = _read_statements(mailbox, message, matter_of)
        fetch_failures += failed
        if failed:
            continue
        state["messages"][key] = {
            "sent_utc": message.get("sentDateTime", ""),
            "courts": [_hash(c) for c in courts],
            "items": items,
            "alerted": False,
        }
    _prune(state, now=now, lookback_hours=lookback_hours, dealt=dealt)

    open_findings: list[dict[str, Any]] = []
    resolved = signed = unverifiable = dealt_with = 0
    by_reason: dict[str, int] = {}
    for key, entry in sorted(state["messages"].items(), key=lambda kv: kv[1].get("sent_utc", "")):
        for index, item in enumerate(entry.get("items", [])):
            if item["status"] == pdf_signature.SIGNED:
                signed += 1
            elif not _is_unsigned(item):
                unverifiable += 1
                by_reason[item["reason"]] = by_reason.get(item["reason"], 0) + 1
            elif _resolved(entry, item, state["messages"]):
                resolved += 1
            elif _finding_id(key, index) in dealt:
                dealt_with += 1
            else:
                open_findings.append(
                    {
                        "id": _finding_id(key, index),
                        "matter_id": item.get("matter_id", ""),
                        "sent_utc": entry.get("sent_utc", ""),
                        "reason": item["reason"],
                    }
                )
                if send_alert is not None and not entry.get("alerted"):
                    outcome = send_alert(alert_text(item, entry, key))
                    if outcome.get("sent") or outcome.get("reason") == "not_configured":
                        entry["alerted"] = True
    report = {
        "schema": SCHEMA,
        "available": True,
        "computed_at": _utc_z(now),
        "lookback_hours": lookback_hours,
        "court_messages": court_messages,
        "statements_checked": signed + unverifiable + resolved + dealt_with + len(open_findings),
        "signed": signed,
        "unverifiable": unverifiable,
        "unverifiable_by_reason": by_reason,
        "fetch_failures": fetch_failures,
        "resolved": resolved,
        "dealt_with": dealt_with,
        "open": open_findings,
    }
    return report, state




def _root() -> Path:
    return Path(os.environ.get("CASEFORGE_TELEMETRY_ROOT") or REPO_ROOT / "telemetry")


def _read_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _dealt_ids() -> frozenset[str]:
    try:
        from monitoring import court_ws_dealt_with

        return court_ws_dealt_with.dealt_ids()
    except Exception as exc:
        print(f"court-ws-signature: the dealt-with list could not be read ({type(exc).__name__})", file=sys.stderr)
        return frozenset()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find unsigned witness statements in emails sent to a court")
    parser.add_argument("--lookback-hours", type=int, default=LOOKBACK_HOURS)
    parser.add_argument("--output", default="", help="Report path (default: telemetry root / court-ws-signature.json)")
    parser.add_argument("--state", default="", help="State path (default: telemetry root / court-ws-signature-state.json)")
    parser.add_argument("--dry-run", action="store_true", help="Print the report; send and write nothing")
    args = parser.parse_args(argv)

    report_path = Path(args.output) if args.output else _root() / REPORT_NAME
    state_path = Path(args.state) if args.state else _root() / STATE_NAME
    now = dt.datetime.now(dt.timezone.utc)
    send: Callable[[str], dict[str, Any]] | None = None
    if not args.dry_run:
        from monitoring import telegram_secretary_alert

        def send(text: str) -> dict[str, Any]:
            return telegram_secretary_alert.send_secretary_alert(text)

    try:
        report, state = scan(graph_mailbox(), _read_state(state_path), now=now, lookback_hours=max(1, args.lookback_hours), send_alert=send, dealt=_dealt_ids())
    except Exception as exc:
        report = {"schema": SCHEMA, "available": False, "computed_at": _utc_z(now), "error": type(exc).__name__}
        state = None
    if args.dry_run:
        print(json.dumps(report, indent=2))
        return 0 if report.get("available") else 1
    _write_json(report_path, report)
    if state is not None:
        _write_json(state_path, state)
    print(
        f"court-ws-signature: {report.get('court_messages', 0)} court email(s), "
        f"{report.get('statements_checked', 0)} statement(s), {len(report.get('open', []))} open, "
        f"{report.get('unverifiable', 0)} unverifiable, {report.get('fetch_failures', 0)} fetch failure(s)"
        if report.get("available")
        else f"court-ws-signature: check failed ({report.get('error')})"
    )
    return 0 if report.get("available") else 1


if __name__ == "__main__":
    raise SystemExit(main())
