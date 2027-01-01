#!/usr/bin/env python3
"Prospect queue: watch enquiries from senders who have no matter."
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT / "tools", REPO_ROOT / "tools" / "mail_intake"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from email_sorter_common import (
    BULK_SENDER_PATTERNS,
    CHAMBERS_DOMAINS,
    FIRM_MAIL_DOMAINS,
    COURT_DOMAINS,
    REFERRALPARTNER_ADDRESSES,
    PROCESS_SERVER_DOMAINS,
)
from mail_intake.core import (
    _add_graph_args,
    list_folder_messages,
    make_mail_client,
    record_runtime,
    sha256_hex,
    utc_now,
    utc_now_z,
)

STATE_SCHEMA = "caseforge.prospect-queue.state.v1"
STATE_KIND = "prospect_queue"
DEFAULT_WINDOW_DAYS = 14
DEFAULT_STATE_SUBPATH = Path("telemetry") / "prospect-queue"
STATE_FILENAME = "state.jsonl"

FIRM_DOMAINS = FIRM_MAIL_DOMAINS
INVOICE_NOTIFICATION_DOMAINS = ("notification.intuit.com",)
IGNORED_ADDRESSES = frozenset(str(a).lower() for a in REFERRALPARTNER_ADDRESSES)
IGNORED_DOMAINS = frozenset(
    str(d).lower()
    for d in (*FIRM_DOMAINS, *COURT_DOMAINS, *CHAMBERS_DOMAINS, *PROCESS_SERVER_DOMAINS, *INVOICE_NOTIFICATION_DOMAINS)
)
IGNORED_LOCAL_PATTERNS = tuple(str(p).lower() for p in BULK_SENDER_PATTERNS)


def address_hash(address: str) -> str:
    "The state key: sha256 of the normalised address, like message_id_hash."
    return sha256_hex(normalise_address(address))


def normalise_address(address: str) -> str:
    return str(address or "").strip().lower()


def is_ignored_sender(address: str) -> bool:
    addr = normalise_address(address)
    if not addr or "@" not in addr:
        return True
    if addr in IGNORED_ADDRESSES:
        return True
    domain = addr.rsplit("@", 1)[1]
    if domain in IGNORED_DOMAINS:
        return True
    return any(addr.startswith(pattern) for pattern in IGNORED_LOCAL_PATTERNS)


def _sender_identity(message: Mapping[str, Any]) -> tuple[str, str]:
    "(address, display name) from a Graph message's from/sender field."
    for field in ("from", "sender"):
        block = message.get(field)
        if isinstance(block, Mapping):
            email = block.get("emailAddress")
            if isinstance(email, Mapping):
                address = normalise_address(str(email.get("address") or ""))
                if address:
                    return address, str(email.get("name") or "").strip()
    return "", ""


def _recipient_addresses(message: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    for field in ("toRecipients", "ccRecipients"):
        for block in message.get(field) or []:
            if isinstance(block, Mapping):
                email = block.get("emailAddress")
                if isinstance(email, Mapping):
                    address = normalise_address(str(email.get("address") or ""))
                    if address:
                        out.append(address)
    return out


def _default_matter_match(query: str) -> bool:
    "Does this address/name resolve to any known matter?"
    import agwu

    return agwu.resolve_client(query, limit=1, caller="prospect_queue._default_matter_match").status == "resolved"


def collect_prospects(
    client: Any,
    since: dt.datetime,
    *,
    top: int = 250,
    match_fn: Callable[[str], bool] | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    "Pure sweep over Graph + the matter matcher. No disk or telemetry writes."
    matcher = match_fn or _default_matter_match
    now = now or utc_now()

    inbound, inbox_truncated = list_folder_messages(client, "Inbox", since, top)
    sent, sent_truncated = list_folder_messages(
        client,
        "SentItems",
        since,
        top,
        select="id,receivedDateTime,sentDateTime,toRecipients,ccRecipients",
    )

    outbound: dict[str, str] = {}
    for message in sent:
        stamp = str(message.get("sentDateTime") or message.get("receivedDateTime") or "")
        for address in _recipient_addresses(message):
            key = address_hash(address)
            if stamp > outbound.get(key, ""):
                outbound[key] = stamp

    by_sender: dict[str, dict[str, Any]] = {}
    for message in inbound:
        address, name = _sender_identity(message)
        if not address or is_ignored_sender(address):
            continue
        received = str(message.get("receivedDateTime") or "")
        row = by_sender.setdefault(
            address,
            {"address": address, "name": name, "first_seen": received, "last_inbound": received, "inbound_count": 0},
        )
        row["inbound_count"] += 1
        row["name"] = row["name"] or name
        if received and (not row["first_seen"] or received < row["first_seen"]):
            row["first_seen"] = received
        if received > row["last_inbound"]:
            row["last_inbound"] = received

    prospects: list[dict[str, Any]] = []
    for address, row in sorted(by_sender.items()):
        if matcher(address):
            continue
        if row["name"] and matcher(row["name"]):
            continue
        key = address_hash(address)
        prospects.append(
            {
                **row,
                "address_hash": key,
                "replied": key in outbound,
                "last_outbound": outbound.get(key, ""),
            }
        )

    truncated: list[str] = []
    if inbox_truncated:
        truncated.append("Inbox")
    if sent_truncated:
        truncated.append("SentItems")
    return {
        "prospects": prospects,
        "outbound": outbound,
        "truncated_folders": truncated,
        "scanned": len(inbound) + len(sent),
    }




def state_path(state_dir: str | Path | None = None) -> Path:
    base = Path(state_dir) if state_dir else REPO_ROOT / DEFAULT_STATE_SUBPATH
    return base / STATE_FILENAME


def load_state(path: Path) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return rows
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except json.JSONDecodeError:
            continue
        key = str(row.get("address_hash") or "")
        if key:
            rows[key] = row
    return rows


def merge_state(
    previous: Mapping[str, Mapping[str, Any]],
    swept: Iterable[Mapping[str, Any]],
    outbound: Mapping[str, str],
    *,
    now_z: str,
) -> dict[str, dict[str, Any]]:
    "Fold a sweep into prior state. PII-safe by construction."
    merged: dict[str, dict[str, Any]] = {}
    swept_keys: set[str] = set()

    for row in swept:
        key = str(row["address_hash"])
        swept_keys.add(key)
        prior = previous.get(key) or {}
        first_seen = str(row.get("first_seen") or "")
        prior_first = str(prior.get("first_seen") or "")
        if prior_first and (not first_seen or prior_first < first_seen):
            first_seen = prior_first
        replied = bool(row.get("replied")) or bool(prior.get("replied"))
        last_outbound = max(str(row.get("last_outbound") or ""), str(prior.get("last_outbound") or ""))
        merged[key] = {
            "schema": STATE_SCHEMA,
            "address_hash": key,
            "first_seen": first_seen,
            "last_inbound": str(row.get("last_inbound") or "") or str(prior.get("last_inbound") or ""),
            "inbound_count": int(row.get("inbound_count") or 0),
            "replied": replied,
            "last_outbound": last_outbound,
            "first_recorded_utc": str(prior.get("first_recorded_utc") or "") or now_z,
            "last_swept_utc": now_z,
        }

    for key, prior in previous.items():
        if key in swept_keys:
            continue
        replied = bool(prior.get("replied")) or key in outbound
        if replied:
            continue
        kept = dict(prior)
        kept["schema"] = STATE_SCHEMA
        kept["last_swept_utc"] = now_z
        merged[key] = kept

    return merged


def save_state(path: Path, rows: Mapping[str, Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows.values(), key=lambda row: str(row.get("first_seen") or ""))
    path.write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in ordered),
        encoding="utf-8",
    )


def _age_days(first_seen: str, now: dt.datetime) -> float:
    try:
        seen = dt.datetime.fromisoformat(str(first_seen).replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return max(0.0, (now - seen).total_seconds() / 86400.0)


def summarise_state(rows: Mapping[str, Mapping[str, Any]], *, now: dt.datetime) -> dict[str, Any]:
    "Counts and max age only — the snapshot ops_supervisor reads. No PII."
    unanswered = [row for row in rows.values() if not row.get("replied")]
    ages = [_age_days(str(row.get("first_seen") or ""), now) for row in unanswered]
    return {
        "prospects": len(rows),
        "unanswered": len(unanswered),
        "oldest_unanswered_age_days": round(max(ages), 2) if ages else 0.0,
    }




def sweep(args: argparse.Namespace) -> dict[str, Any]:
    window_days = max(1, int(getattr(args, "window_days", DEFAULT_WINDOW_DAYS) or DEFAULT_WINDOW_DAYS))
    top = max(1, int(getattr(args, "top", 250) or 250))
    dry_run = bool(getattr(args, "dry_run", False))
    now = utc_now()
    now_z = utc_now_z()
    since = (now - dt.timedelta(days=window_days)).replace(microsecond=0)

    client = make_mail_client(args)
    collected = collect_prospects(client, since, top=top)

    path = state_path(getattr(args, "state_dir", "") or None)
    previous = load_state(path)
    merged = merge_state(previous, collected["prospects"], collected["outbound"], now_z=now_z)
    summary = summarise_state(merged, now=now)

    result = {
        "dry_run": dry_run,
        "window_days": window_days,
        "since": since.isoformat().replace("+00:00", "Z"),
        "scanned": collected["scanned"],
        "window_complete": not collected["truncated_folders"],
        "truncated_folders": collected["truncated_folders"],
        **summary,
    }
    if dry_run:
        return result

    save_state(path, merged)
    state_rel = "telemetry/prospect-queue/state.jsonl"
    record_runtime("prospect-queue sweep", ["tools/mail_intake"], [state_rel], result)

    try:
        from telemetry_sqlite import record_state_snapshot

        record_state_snapshot(
            STATE_KIND,
            "tools/mail_intake/prospect_queue.py sweep",
            {
                **summary,
                "window_days": window_days,
                "window_complete": result["window_complete"],
                "truncated_folders": result["truncated_folders"],
                "swept_utc": now_z,
            },
        )
    except Exception:
        pass
    return result


def report(args: argparse.Namespace) -> dict[str, Any]:
    "The aged queue, oldest unanswered first. Identity resolved live from Graph."
    window_days = max(1, int(getattr(args, "window_days", DEFAULT_WINDOW_DAYS) or DEFAULT_WINDOW_DAYS))
    top = max(1, int(getattr(args, "top", 250) or 250))
    now = utc_now()
    since = (now - dt.timedelta(days=window_days)).replace(microsecond=0)

    path = state_path(getattr(args, "state_dir", "") or None)
    rows = load_state(path)

    display: dict[str, tuple[str, str]] = {}
    try:
        client = make_mail_client(args)
        inbound, _ = list_folder_messages(client, "Inbox", since, top)
        for message in inbound:
            address, name = _sender_identity(message)
            if address:
                display.setdefault(address_hash(address), (address, name))
    except Exception as exc:
        print(f"(live Graph display unavailable: {type(exc).__name__}; showing hashes only)")

    def sort_key(row: Mapping[str, Any]) -> tuple[int, str]:
        return (1 if row.get("replied") else 0, str(row.get("first_seen") or ""))

    ordered = sorted(rows.values(), key=sort_key)
    lines: list[dict[str, Any]] = []
    for row in ordered:
        key = str(row.get("address_hash") or "")
        address, name = display.get(key, ("", ""))
        lines.append(
            {
                "who": address or f"[aged out of window] {key[:12]}…",
                "name": name,
                "first_seen": str(row.get("first_seen") or ""),
                "last_inbound": str(row.get("last_inbound") or ""),
                "messages": int(row.get("inbound_count") or 0),
                "replied": bool(row.get("replied")),
                "age_days": round(_age_days(str(row.get("first_seen") or ""), now), 1),
            }
        )

    summary = summarise_state(rows, now=now)
    if bool(getattr(args, "json", False)):
        print(json.dumps({**summary, "rows": lines}, indent=2))
        return {**summary, "rows": lines}

    if not lines:
        print("Prospect queue is empty.")
        return {**summary, "rows": []}
    print(f"{summary['unanswered']} unanswered of {summary['prospects']} prospect(s); oldest unanswered {summary['oldest_unanswered_age_days']}d")
    print(f"{'AGE':>6}  {'ANSWERED':8}  {'MSGS':>4}  {'FIRST SEEN':20}  WHO")
    for line in lines:
        who = line["who"] + (f" ({line['name']})" if line["name"] else "")
        print(
            f"{line['age_days']:>5.1f}d  {'yes' if line['replied'] else 'NO':8}  "
            f"{line['messages']:>4}  {line['first_seen'][:19]:20}  {who}"
        )
    return {**summary, "rows": lines}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    for name, handler in (("sweep", sweep), ("report", report)):
        cmd = sub.add_parser(name)
        _add_graph_args(cmd)
        cmd.add_argument("--window-days", type=int, default=DEFAULT_WINDOW_DAYS)
        cmd.add_argument("--top", type=int, default=250)
        cmd.add_argument("--state-dir", default="")
        if name == "sweep":
            cmd.add_argument("--dry-run", action="store_true")
        else:
            cmd.add_argument("--json", action="store_true")
        cmd.set_defaults(handler=handler)

    args = parser.parse_args(argv)
    result = args.handler(args)
    if args.command == "sweep":
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
