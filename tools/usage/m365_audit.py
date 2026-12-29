#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Iterator, TextIO

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from usage import ms_audit_ingest as _ingest

GRAPH = "https://graph.microsoft.com/v1.0"
QUERIES_URL = f"{GRAPH}/security/auditLog/queries"
POLL_SECONDS = 15
DEFAULT_TIMEOUT = 900
MAX_WINDOW_DAYS = 31
DONE_STATES = ("succeeded", "failed", "cancelled")

FILE_RECORD_TYPES = ("sharePointFileOperation", "sharePointSharingOperation")
MAIL_RECORD_TYPES = ("exchangeItem", "exchangeItemGroup", "exchangeAdmin")
SIGNIN_RECORD_TYPES = ("azureActiveDirectoryStsLogon", "azureActiveDirectoryAccountLogon", "azureActiveDirectory")
OTHER_FILE_RECORD_TYPES = ("sharePoint", "oneDrive")

OP_GROUPS: dict[str, tuple[str, ...]] = {
    "folder": ("FolderCreated", "FolderDeleted", "FolderDeletedFirstStageRecycleBin", "FolderDeletedSecondStageRecycleBin",
               "FolderRecycled", "FolderMoved", "FolderRenamed", "FolderRestored", "FolderCopied", "FolderModified"),
    "file": ("FileUploaded", "FileModified", "FileRenamed", "FileMoved", "FileRecycled", "FileDeleted",
             "FileDeletedFirstStageRecycleBin", "FileDeletedSecondStageRecycleBin", "FileCopied", "FileRestored"),
    "file-reads": ("FileAccessed", "FileDownloaded", "FilePreviewed", "FileSyncDownloadedFull"),
    "sharing": ("SharingSet", "SharingInvitationCreated", "AnonymousLinkCreated", "CompanyLinkCreated", "SecureLinkCreated",
                "AddedToSecureLink", "SharingRevoked"),
    "mail": ("Create", "Update", "Move", "MoveToDeletedItems", "SoftDelete", "HardDelete", "Send", "SendAs", "SendOnBehalf",
             "MailItemsAccessed", "UpdateInboxRules", "New-InboxRule", "Set-InboxRule"),
    "signin": ("UserLoggedIn", "UserLoginFailed", "Add user.", "Update user.", "Add member to role.", "Consent to application.",
               "Add service principal.", "Add service principal credentials."),
}
GROUP_FLAG = {"mail": "--include-mail", "signin": "--include-signins"}

Http = Callable[[str, str, "dict[str, Any] | None", "dict[str, str]"], "tuple[int, dict[str, Any]]"]


class AuditCliError(RuntimeError):
    pass




def parse_when(text: str, *, now: dt.datetime) -> dt.datetime:
    value = text.strip()
    if value == "now":
        return now
    if value[:-1].isdigit() and value[-1:] in ("d", "h"):
        amount = int(value[:-1])
        return now - (dt.timedelta(days=amount) if value.endswith("d") else dt.timedelta(hours=amount))
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AuditCliError(f"not a date: {text!r} (use YYYY-MM-DD, an ISO date-time, 'now', or e.g. 3d / 12h)") from exc
    return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed.astimezone(dt.timezone.utc)


def _stamp(when: dt.datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_query(args: argparse.Namespace, *, now: dt.datetime) -> dict[str, Any]:
    start = parse_when(args.since, now=now)
    end = parse_when(args.until, now=now) if args.until else now
    if end <= start:
        raise AuditCliError("--until must be after --since")
    if end - start > dt.timedelta(days=MAX_WINDOW_DAYS) and not args.long_window:
        raise AuditCliError(f"the window is {(end - start).days} days; the cap is {MAX_WINDOW_DAYS}. Narrow it, or pass --long-window")

    allowed = set(FILE_RECORD_TYPES) | set(OTHER_FILE_RECORD_TYPES)
    if args.include_mail:
        allowed |= set(MAIL_RECORD_TYPES)
    if args.include_signins:
        allowed |= set(SIGNIN_RECORD_TYPES)
    if args.record_type:
        record_types = list(dict.fromkeys(args.record_type))
        for name in record_types:
            if name in MAIL_RECORD_TYPES and not args.include_mail:
                raise AuditCliError(f"record type {name} is mailbox data: pass --include-mail to search it")
            if name in SIGNIN_RECORD_TYPES and not args.include_signins:
                raise AuditCliError(f"record type {name} is sign-in or directory data: pass --include-signins to search it")
            if name not in allowed:
                raise AuditCliError(f"unknown record type {name}; known: {', '.join(sorted(allowed))}")
    else:
        record_types = list(FILE_RECORD_TYPES)
        if args.include_mail:
            record_types += MAIL_RECORD_TYPES
        if args.include_signins:
            record_types += SIGNIN_RECORD_TYPES

    operations: list[str] = list(args.op or [])
    for group in args.groups or []:
        operations += OP_GROUPS[group]
    for group, flag in GROUP_FLAG.items():
        needs = {"mail": args.include_mail, "signin": args.include_signins}[group]
        if not needs and (group in (args.groups or []) or any(op in OP_GROUPS[group] for op in args.op or [])):
            raise AuditCliError(f"{group} operations need {flag}")

    body: dict[str, Any] = {
        "displayName": f"m365-audit-cli {_stamp(start)}..{_stamp(end)}",
        "filterStartDateTime": _stamp(start),
        "filterEndDateTime": _stamp(end),
        "recordTypeFilters": record_types,
    }
    if operations:
        body["operationFilters"] = list(dict.fromkeys(operations))
    if args.keyword:
        body["keywordFilter"] = args.keyword
    if args.user:
        body["userPrincipalNameFilters"] = list(dict.fromkeys(args.user))
    if args.object:
        body["objectIdFilters"] = list(dict.fromkeys(args.object))
    return body




def _record_telemetry(method: str, url: str, status: int, started: float) -> None:
    try:
        import telemetry_sqlite

        telemetry_sqlite.record_graph_api_call({
            "timestamp": telemetry_sqlite.utc_now_z(), "type": "m365_audit_query", "method": method, "url": url,
            "status": status, "success": status in (200, 201), "duration_ms": int((time.monotonic() - started) * 1000),
            "runtime_label": "m365_audit",
        })
    except Exception:
        pass


def create_query(http: Http, headers: dict[str, str], body: dict[str, Any]) -> str:
    started = time.monotonic()
    status, reply = http("POST", QUERIES_URL, body, headers)
    _record_telemetry("POST", QUERIES_URL, status, started)
    if status not in (200, 201) or "id" not in reply:
        raise AuditCliError(f"Microsoft would not start the audit search ({status}): {str(reply.get('error', ''))[:200]}")
    return str(reply["id"])


def wait_for(http: Http, headers: dict[str, str], query_id: str, *, timeout: float, err: TextIO,
             sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
             poll: float = POLL_SECONDS) -> str:
    started = clock()
    last = ""
    while True:
        status, reply = http("GET", f"{QUERIES_URL}/{query_id}", None, headers)
        if status != 200:
            raise AuditCliError(f"could not read the audit search status ({status})")
        state = str(reply.get("status") or "unknown")
        waited = int(clock() - started)
        if state != last or waited % 60 < poll:
            print(f"m365_audit: search {query_id} {state} ({waited // 60}m{waited % 60:02d}s)", file=err, flush=True)
            last = state
        if state in DONE_STATES:
            return state
        if clock() - started + poll > timeout:
            return "timeout"
        sleep(poll)


def iter_records(http: Http, headers: dict[str, str], query_id: str, *, limit: int | None = None) -> Iterator[dict[str, Any]]:
    url: str | None = f"{QUERIES_URL}/{query_id}/records?$top=1000"
    seen = 0
    while url:
        status, page = http("GET", url, None, headers)
        if status != 200:
            raise AuditCliError(f"could not read the audit records ({status})")
        for record in page.get("value", []):
            if limit is not None and seen >= limit:
                return
            seen += 1
            yield record
        url = page.get("@odata.nextLink")




def _join(folder: Any, name: Any) -> str:
    folder_text = urllib.parse.unquote(str(folder or "")).strip("/")
    name_text = str(name or "").strip()
    return f"{folder_text}/{name_text}".strip("/") if name_text else folder_text


def describe(record: dict[str, Any]) -> str:
    data = record.get("auditData") or {}
    when = str(record.get("createdDateTime") or "")[:19].replace("T", " ")
    user = record.get("userPrincipalName") or record.get("userId") or "-"
    source = _join(data.get("SourceRelativeUrl"), data.get("SourceFileName"))
    dest = _join(data.get("DestinationRelativeUrl"), data.get("DestinationFileName"))
    if source:
        path = f"{source} -> {dest}" if dest and dest != source else source
    elif data.get("Item") or data.get("AffectedItems") or data.get("Folder"):
        item = data.get("Item") or ((data.get("AffectedItems") or [{}])[0] or {})
        folder = (item.get("ParentFolder") or {}).get("Path") or (data.get("Folder") or {}).get("Path") or ""
        path = f"{folder} :: {item.get('Subject') or ''}".strip(" :")
        moved_to = (data.get("DestFolder") or {}).get("Path")
        if moved_to:
            path += f" -> {moved_to}"
    else:
        path = str(data.get("ObjectId") or record.get("objectId") or "")
    address = data.get("ClientIP") or data.get("ClientIPAddress") or data.get("ActorIpAddress") or "-"
    return f"{when}Z  {record.get('operation') or '-'}  {user}  {path or '-'}  {address}"


def print_records(records: Iterator[dict[str, Any]], *, as_json: bool, out: TextIO) -> int:
    count = 0
    for record in records:
        print(json.dumps(record, ensure_ascii=False) if as_json else describe(record), file=out, flush=True)
        count += 1
    return count




def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _finish(http: Http, headers: dict[str, str], query_id: str, args: argparse.Namespace, *, out: TextIO, err: TextIO,
            sleep: Callable[[float], None], clock: Callable[[], float]) -> int:
    state = wait_for(http, headers, query_id, timeout=args.timeout, err=err, sleep=sleep, clock=clock)
    if state == "timeout":
        print(f"m365_audit: still running after {args.timeout}s; Microsoft keeps building it. Read it later with: "
              f"python3 tools/usage/m365_audit.py show {query_id}", file=err)
        return 3
    if state != "succeeded":
        print(f"m365_audit: the audit search {state}", file=err)
        return 1
    count = print_records(iter_records(http, headers, query_id, limit=args.limit), as_json=args.json, out=out)
    print(f"m365_audit: {count} record(s); search id {query_id}", file=err)
    return 0


def cmd_ops(out: TextIO) -> int:
    for group, operations in OP_GROUPS.items():
        flag = GROUP_FLAG.get(group)
        print(f"{group}{f'  (needs {flag})' if flag else ''}:", file=out)
        print("  " + ", ".join(operations), file=out)
    print("record types: default " + ", ".join(FILE_RECORD_TYPES) + "; also " + ", ".join(OTHER_FILE_RECORD_TYPES)
          + "; --include-mail " + ", ".join(MAIL_RECORD_TYPES) + "; --include-signins " + ", ".join(SIGNIN_RECORD_TYPES), file=out)
    return 0


def cmd_queries(http: Http, headers: dict[str, str], out: TextIO) -> int:
    status, reply = http("GET", f"{QUERIES_URL}?$top=20", None, headers)
    if status != 200:
        raise AuditCliError(f"could not list the audit searches ({status})")
    for query in reply.get("value", []):
        print(f"{query.get('id')}  {query.get('status')}  {query.get('filterStartDateTime')}..{query.get('filterEndDateTime')}  "
              f"{query.get('displayName')}", file=out)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Search the Microsoft 365 audit log (read-only).")
    sub = parser.add_subparsers(dest="command", required=True)

    search = sub.add_parser("search", help="start an audit search and print what it finds")
    search.add_argument("--since", default="1d", help="start: YYYY-MM-DD (UTC), ISO date-time, or 3d / 12h back (default 1d)")
    search.add_argument("--until", help="end (default now)")
    search.add_argument("--keyword", help="free text Microsoft matches anywhere in the record (a name, a folder)")
    search.add_argument("--op", action="append", help="operation name, repeatable (see 'ops')")
    search.add_argument("--user", action="append", help="user principal name, repeatable")
    search.add_argument("--object", action="append", help="object id or URL, repeatable")
    search.add_argument("--record-type", action="append", help="record type, repeatable (replaces the default set)")
    for group in OP_GROUPS:
        search.add_argument(f"--{group}-ops", dest="groups", action="append_const", const=group,
                            help=f"all {group} operations" + (f" (needs {GROUP_FLAG[group]})" if group in GROUP_FLAG else ""))
    search.add_argument("--include-mail", action="store_true", help="also search mailbox records (off by default)")
    search.add_argument("--include-signins", action="store_true", help="also search sign-in and directory records (off by default)")
    search.add_argument("--long-window", action="store_true", help=f"allow a window over {MAX_WINDOW_DAYS} days")
    search.add_argument("--dry-run", action="store_true", help="print the search body and stop")

    show = sub.add_parser("show", help="read the results of an earlier search again")
    show.add_argument("query_id")

    for command in (search, show):
        command.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help=f"seconds to wait (default {DEFAULT_TIMEOUT})")
        command.add_argument("--limit", type=int, help="print at most this many records")
        command.add_argument("--json", action="store_true", help="one raw JSON record per line")

    sub.add_parser("ops", help="list operation names, grouped")
    sub.add_parser("queries", help="list recent audit searches and their ids")
    return parser


def main(argv: list[str] | None = None, *, http: Http | None = None, token: Callable[[Http], str] | None = None,
         sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
         now: dt.datetime | None = None, out: TextIO | None = None, err: TextIO | None = None) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    http = http or _ingest._http
    token = token or _ingest._token
    args = build_parser().parse_args(argv)
    try:
        if args.command == "ops":
            return cmd_ops(out)
        if args.command == "search":
            body = build_query(args, now=now or dt.datetime.now(dt.timezone.utc))
            if args.dry_run:
                print(json.dumps(body, indent=2), file=out)
                return 0
        try:
            headers = _headers(token(http))
        except (_ingest.AuditIngestError, RuntimeError) as exc:
            raise AuditCliError(f"could not sign in as the audit-log app: {exc}") from exc
        if args.command == "queries":
            return cmd_queries(http, headers, out)
        if args.command == "search":
            query_id = create_query(http, headers, body)
            print(f"m365_audit: search {query_id} started; Microsoft usually takes a few minutes", file=err, flush=True)
        else:
            query_id = args.query_id
        return _finish(http, headers, query_id, args, out=out, err=err, sleep=sleep, clock=clock)
    except AuditCliError as exc:
        print(f"m365_audit: {exc}", file=err)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
