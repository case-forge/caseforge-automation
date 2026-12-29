#!/usr/bin/env python3

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TELEMETRY_ROOT = REPO_ROOT / "telemetry"
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from london_time import london_today

STATE_DIR = TELEMETRY_ROOT / "state"
LAST_STARTUP_STATE = STATE_DIR / "last-startup.json"
GRAPH_CLIENT_STATUS_STATE = Path("/dev/shm/caseforge/client-live-status.json")
GRAPH_STARTUP_HEALTH = TELEMETRY_ROOT / "graph-startup-health.json"
GRAPH_OUTPUT_DIR = TELEMETRY_ROOT / "graph-startup"
STARTUP_SCORECARD_DIR = TELEMETRY_ROOT / "startup-scorecards"
RUNTIME_EVENTS = TELEMETRY_ROOT / "runtime-activation-events.jsonl"
EMAIL_FILING_STATE = TELEMETRY_ROOT / "email-filing" / "email-filing-state.json"
EMAIL_FILING_REGISTER = TELEMETRY_ROOT / "email-filing" / "email-filing-register.jsonl"

COOLDOWN_MINUTES_DEFAULT = 10


def kv_shell_hint() -> str:
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    import firm_profile

    vault = firm_profile.load_profile().key_vault_name
    return f'eval "$(python tools/load_kv_secrets.py --vault {vault} --shell)"'

_WORKING_DAYS_SKIP = {5, 6}
_MATTER_ID_CACHE: Dict[str, str] = {}


def _working_days_between(start: dt.date, end: dt.date) -> int:
    count = 0
    current = start + dt.timedelta(days=1)
    while current <= end:
        if current.weekday() not in _WORKING_DAYS_SKIP:
            count += 1
        current += dt.timedelta(days=1)
    return count


def _day_name(d: dt.date) -> str:
    return d.strftime("%A")



def _read_last_startup() -> Optional[Dict[str, Any]]:
    if LAST_STARTUP_STATE.exists():
        try:
            return json.loads(LAST_STARTUP_STATE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return None


def _write_last_startup(payload: Dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LAST_STARTUP_STATE.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def resolve_telemetry_flush_conn() -> str:
    from env_config import get as caseforge_env_get

    return (
        caseforge_env_get("CASEFORGE_CLIENTDB_PG_URL")
        or caseforge_env_get("LOCAL_SQL_CONNECTION_STRING")
        or caseforge_env_get("AZURE_SQL_CONNECTION_STRING")
    )


def _warm_up_sql() -> None:
    if os.getenv("LOCAL_SQLITE_PATH", "").strip():
        return
    conn_str = (
        os.getenv("CASEFORGE_CLIENTDB_PG_URL", "").strip()
        or os.getenv("LOCAL_SQL_CONNECTION_STRING", "").strip()
        or os.getenv("AZURE_SQL_CONNECTION_STRING", "").strip()
    )
    if not conn_str:
        return
    import time
    deadline = time.monotonic() + 120
    attempt = 0
    while time.monotonic() < deadline:
        attempt += 1
        try:
            sys.path.insert(0, str(TOOLS_DIR))
            from clientdb_sql import get_connection
            with get_connection() as conn:
                conn.execute("SELECT 1").fetchone()
            if attempt > 1:
                print(f"  [sql-warmup] SQL resumed after {attempt} attempts", flush=True)
            return
        except Exception as exc:
            if "40613" in str(exc) or "not currently available" in str(exc):
                time.sleep(15)
            else:
                return
    print("  [sql-warmup] SQL did not resume within 2 min — continuing without SQL", flush=True)


def _check_cooldown(cooldown_minutes: int, force: bool) -> tuple[bool, int]:
    if force:
        return False, 0
    state = _read_last_startup()
    if not state:
        return False, 0
    if not state.get("success", False):
        return False, 0
    last_run_str = state.get("run_utc", "")
    if not last_run_str:
        return False, 0
    try:
        last_run = dt.datetime.fromisoformat(last_run_str.replace("Z", "+00:00"))
        now = dt.datetime.now(dt.timezone.utc)
        elapsed = int((now - last_run).total_seconds() / 60)
        if elapsed < cooldown_minutes:
            return True, elapsed
        return False, elapsed
    except Exception:
        return False, 0



def _run_script(script: Path, args: List[str], label: str, timeout: int = 300) -> tuple[bool, str, str]:
    cmd = [sys.executable, str(script)] + args
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(REPO_ROOT),
        )
        success = result.returncode == 0
        return success, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        return False, "", f"{label} timed out after {timeout}s"
    except Exception as exc:
        return False, "", f"{label} failed to launch: {exc}"


def _print_section(title: str, emoji: str = "▶") -> None:
    print(f"\n{emoji}  {title}", flush=True)


def _print_ok(msg: str) -> None:
    print(f"   ✅ {msg}", flush=True)


def _print_warn(msg: str) -> None:
    print(f"   ⚠️  {msg}", file=sys.stderr, flush=True)


def _print_info(msg: str) -> None:
    print(f"   {msg}", flush=True)



def _load_client_statuses() -> List[Dict[str, Any]]:
    if not GRAPH_CLIENT_STATUS_STATE.exists():
        return []
    try:
        data = json.loads(GRAPH_CLIENT_STATUS_STATE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and "clients" in data:
            clients_val = data["clients"]
            if isinstance(clients_val, dict):
                return list(clients_val.values())
            return clients_val
    except Exception:
        pass
    return []


def _normalise_name(value: str) -> str:
    import re

    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _matter_id_for_client(client_name: str) -> str:
    key = _normalise_name(client_name)
    if key in _MATTER_ID_CACHE:
        return _MATTER_ID_CACHE[key]
    result = ""
    try:
        sys.path.insert(0, str(TOOLS_DIR))
        import agwu

        rows = [
            m.row
            for m in agwu.resolve_client(client_name, limit=5, caller="startup_monitor._matter_id_for_client").matches
            if "exact_search" in m.match_sources
        ]
        exact_rows = [
            row
            for row in rows
            if key
            and key
            in {
                _normalise_name(str(row.get("client_name", ""))),
                _normalise_name(str(row.get("matter_name", ""))),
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


def _client_paths_from_report(report_json: Optional[Path]) -> Dict[str, List[str]]:
    if not report_json or not report_json.exists():
        return {}
    try:
        payload = json.loads(report_json.read_text(encoding="utf-8"))
    except Exception:
        return {}
    rows = payload.get("rows", []) if isinstance(payload, dict) else []
    paths_by_client: Dict[str, List[str]] = {}
    iterable_rows = rows if isinstance(rows, list) else []
    for row in iterable_rows:
        if not isinstance(row, dict):
            continue
        client = str(row.get("client_match", "")).strip()
        path = str(row.get("proposed_destination_folder", "")).strip()
        if client and path:
            paths_by_client.setdefault(client, []).append(path)
    return {client: list(dict.fromkeys(paths)) for client, paths in paths_by_client.items()}




def _background_casework_skip_reason(client: Dict[str, Any], paths_by_client: Dict[str, List[str]]) -> str:
    client_name = str(client.get("client") or client.get("name") or "").strip()
    if not client_name:
        return ""
    from onboarding.pipeline import billed

    is_billed, why = billed.is_billed(_matter_id_for_client(client_name), *paths_by_client.get(client_name, []))
    return f"Matter is billed ({why})." if is_billed else ""


def _filter_background_casework_statuses(
    statuses: List[Dict[str, Any]], report_json: Optional[Path]
) -> tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    paths_by_client = _client_paths_from_report(report_json)
    allowed: List[Dict[str, Any]] = []
    excluded: List[Dict[str, str]] = []
    for status in statuses:
        reason = _background_casework_skip_reason(status, paths_by_client)
        if reason:
            excluded.append(
                {
                    "client": str(status.get("client") or status.get("name") or "").strip(),
                    "reason": reason,
                }
            )
            continue
        allowed.append(status)
    return allowed, excluded


def _parse_hearing_date(text: str) -> Optional[dt.date]:
    if not text:
        return None
    import re
    patterns = [
        r"(\d{4}-\d{2}-\d{2})",
        r"(\d{1,2})[./](\d{1,2})[./](\d{4})",
        r"(\d{1,2})[./](\d{1,2})[./](\d{2})",
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            try:
                if len(m.groups()) == 1:
                    return dt.date.fromisoformat(m.group(1))
                d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
                if y < 100:
                    y += 2000
                return dt.date(y, mo, d)
            except Exception:
                continue
    return None


def _get_hearing_tranches(
    statuses: List[Dict[str, Any]], today: dt.date
) -> Dict[str, List[Dict[str, Any]]]:
    tranches: Dict[str, List[Dict[str, Any]]] = {
        "same_day": [],
        "high": [],
        "normal": [],
        "low": [],
    }
    for client in statuses:
        hearing_text = (
            client.get("next_hearing_text")
            or client.get("next_hearing")
            or client.get("NextHearing")
            or ""
        )
        hearing_date = _parse_hearing_date(str(hearing_text))
        if not hearing_date:
            continue
        if hearing_date < today:
            continue
        if hearing_date == today:
            tranches["same_day"].append(client)
            continue
        wd = _working_days_between(today, hearing_date)
        if wd <= 3:
            tranches["high"].append(client)
        elif wd <= 7:
            tranches["normal"].append(client)
        elif wd <= 14:
            tranches["low"].append(client)
    return tranches


def _format_tranche_line(client: Dict[str, Any], today: dt.date) -> str:
    name = client.get("client") or client.get("name") or "Unknown"
    hearing_text = (
        client.get("next_hearing_text")
        or client.get("next_hearing")
        or client.get("NextHearing")
        or ""
    )
    hearing_date = _parse_hearing_date(str(hearing_text))
    if hearing_date:
        wd = _working_days_between(today, hearing_date)
        day_name = _day_name(hearing_date)
        date_str = hearing_date.strftime("%d %B %Y")
        wd_label = "same day" if hearing_date == today else f"{wd} working day{'s' if wd != 1 else ''}"
        return f"  • {name} — {day_name} {date_str} ({wd_label})"
    return f"  • {name} — {hearing_text}"


def _print_hearing_tranches(tranches: Dict[str, List[Dict[str, Any]]], today: dt.date) -> None:
    _print_section("HEARING WATCH", "📅")

    if tranches["same_day"]:
        print("  🔴 SAME DAY (act now):")
        for c in tranches["same_day"]:
            print(_format_tranche_line(c, today))

    if tranches["high"]:
        print("  🟠 HIGH — within 3 working days:")
        for c in tranches["high"]:
            print(_format_tranche_line(c, today))

    if tranches["normal"]:
        print("  🟡 NORMAL — within 7 working days:")
        for c in tranches["normal"]:
            print(_format_tranche_line(c, today))

    if tranches["low"]:
        print("  🟢 LOW — within 14 working days:")
        for c in tranches["low"]:
            print(_format_tranche_line(c, today))

    total = sum(len(v) for v in tranches.values())
    if total == 0:
        print("  No hearings within the next 14 working days in state file.")



def _append_activation_event(payload: Dict[str, Any]) -> None:
    TELEMETRY_ROOT.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    with open(RUNTIME_EVENTS, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _write_graph_health(success: bool, error: str, source: str) -> None:
    TELEMETRY_ROOT.mkdir(parents=True, exist_ok=True)
    existing: Dict[str, Any] = {}
    if GRAPH_STARTUP_HEALTH.exists():
        try:
            existing = json.loads(GRAPH_STARTUP_HEALTH.read_text(encoding="utf-8"))
        except Exception:
            pass

    existing.update({
        "updated_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "graph_path_active": True,
        "last_success": success,
        "last_error": error,
        "last_source": source,
    })
    GRAPH_STARTUP_HEALTH.write_text(
        json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8"
    )



def _check_credentials() -> tuple[bool, str]:
    required = {
        "GRAPH_TENANT_ID": os.getenv("GRAPH_TENANT_ID", ""),
        "GRAPH_MAIL_CLIENT_ID": os.getenv("GRAPH_MAIL_CLIENT_ID", ""),
        "GRAPH_MAIL_CLIENT_SECRET": os.getenv("GRAPH_MAIL_CLIENT_SECRET", ""),
        "GRAPH_MAILBOX_UPN": os.getenv("GRAPH_MAILBOX_UPN", ""),
    }
    missing = [k for k, v in required.items() if not v]
    if missing:
        return False, f"Missing env vars: {', '.join(missing)}"
    return True, ""



def _write_scorecard(payload: Dict[str, Any]) -> Path:
    STARTUP_SCORECARD_DIR.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    path = STARTUP_SCORECARD_DIR / f"scorecard-{ts}.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path



def _find_latest_graph_report() -> Optional[Path]:
    if not GRAPH_OUTPUT_DIR.exists():
        return None
    candidates = sorted(GRAPH_OUTPUT_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0] if candidates else None


def _env_flag(name: str) -> bool:
    return str(os.getenv(name, "")).strip().lower() in {"1", "true", "yes", "on"}


def _counsel_followup_enabled(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "enable_counsel_followup", False)) or _env_flag("CASEFORGE_STARTUP_COUNSEL_FOLLOWUP")



def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="CaseForge Startup Monitor — Graph-backed orchestrator")
    parser.add_argument("--auto", action="store_true",
                        help="Non-interactive mode (no prompts, cooldown enforced)")
    parser.add_argument("--force", action="store_true",
                        help="Bypass cooldown check")
    parser.add_argument("--cooldown-minutes", type=int, default=COOLDOWN_MINUTES_DEFAULT,
                        help=f"Cooldown in minutes (default: {COOLDOWN_MINUTES_DEFAULT})")
    parser.add_argument("--since", default="",
                        help="Override since-date for Graph scan (ISO date or 'yesterday')")
    parser.add_argument("--dry-run", action="store_true",
                        help="Pass --dry-run to all sub-scripts; no writes")
    parser.add_argument("--skip-email-filing", action="store_true",
                        help="Skip the startup email filing pass")
    parser.add_argument("--skip-hearing-calendar", action="store_true",
                        help="No effect: the Outlook hearing calendar sync is retired (kept so existing invocations still parse)")
    parser.add_argument("--skip-counsel-followup", action="store_true",
                        help="Skip the counsel follow-up drafts")
    parser.add_argument("--enable-counsel-followup", action="store_true",
                        help="Opt in to counsel follow-up draft creation. "
                             "Default is off unless CASEFORGE_STARTUP_COUNSEL_FOLLOWUP=1.")
    parser.add_argument("--skip-bundle-sync", action="store_true",
                        help="No effect: the bundle → To Do sync is retired (kept so existing invocations still parse)")
    parser.add_argument("--skip-todo-lint", action="store_true",
                        help="No effect: the To Do lint is retired (kept so existing invocations still parse)")
    parser.add_argument("--graph-scan-timeout", type=int, default=1800,
                        help="Ceiling in seconds for the Graph mailbox scan. The scan is "
                             "incremental from a state-file watermark, so after any gap in "
                             "runs the next scan is a catch-up over the whole gap; the old "
                             "flat 300s ceiling made a long gap unrecoverable (the scan "
                             "timed out before writing state, so every retry faced the "
                             "same backlog — the 13 July → 8 August livelock, #145).")
    parser.add_argument("--graph-top", type=int, default=50,
                        help="Page size for Graph API mail queries (default: 50). "
                             "All emails since last scan are fetched via pagination — this is not a cap.")
    parser.add_argument("--graph-folder", default="Inbox,SentItems",
                        help="Comma-separated mailbox folders to scan")
    parser.add_argument("--repo-root", default=str(REPO_ROOT),
                        help="Repository root path")
    parser.add_argument("--model", default="",
                        help="Model/agent label for telemetry (overrides CASEFORGE_MODEL_LABEL env var)")
    parser.add_argument("--output-scorecard-path", default="",
                        help="If set, write the scorecard file path to this file after the run")
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    repo_root = Path(args.repo_root)
    today = london_today()
    now_utc = dt.datetime.now(dt.timezone.utc)
    is_friday = today.weekday() == 4

    runtime_label = os.getenv("CASEFORGE_RUNTIME_LABEL", f"python-{sys.version_info.major}.{sys.version_info.minor}")
    model_label = args.model or os.getenv("CASEFORGE_MODEL_LABEL", os.getenv("MODEL_NAME", "unspecified-model"))

    print(f"\n{'='*60}")
    print(f"  CaseForge STARTUP MONITOR — {today.strftime('%A %d %B %Y')}")
    print(f"  Runtime: {runtime_label} | Model: {model_label}")
    print(f"{'='*60}\n")

    _warm_up_sql()

    should_skip, elapsed_minutes = _check_cooldown(args.cooldown_minutes, args.force)
    if should_skip:
        wait = args.cooldown_minutes - elapsed_minutes
        print(f"⏳ Cooldown active — last run {elapsed_minutes} min ago. "
              f"Next run in ~{wait} min. Use --force to override.")
        _append_activation_event({
            "event": "startup_cooldown_skip",
            "run_utc": now_utc.isoformat().replace("+00:00", "Z"),
            "elapsed_minutes": elapsed_minutes,
            "cooldown_minutes": args.cooldown_minutes,
        })
        return

    creds_ok, creds_error = _check_credentials()
    if not creds_ok:
        print(f"❌ Credentials not loaded: {creds_error}")
        print(f"   Run: {kv_shell_hint()}")
        _write_graph_health(False, creds_error, "credential-check")
        raise SystemExit(1)

    run_start_utc = now_utc.isoformat().replace("+00:00", "Z")
    files_read: List[str] = []
    files_written: List[str] = []
    sub_results: Dict[str, Any] = {}

    _print_section("GRAPH MAILBOX SCAN", "📬")
    graph_script = TOOLS_DIR / "startup" / "graph_startup_sorter_readonly.py"
    graph_args = [
        "--repo-root", str(repo_root),
        "--top", str(args.graph_top),
        "--output-dir", str(GRAPH_OUTPUT_DIR),
    ]
    if args.since:
        graph_args += ["--since-iso", args.since]
    if args.dry_run:
        graph_args += ["--no-write-state"]

    graph_ok, graph_stdout, graph_stderr = _run_script(
        graph_script, graph_args, "Graph scan", timeout=args.graph_scan_timeout
    )
    sub_results["graph_scan"] = {"success": graph_ok, "error": graph_stderr.strip()[:500] if not graph_ok else ""}

    if graph_ok:
        _print_ok("Mailbox scan complete")
        _write_graph_health(True, "", "graph-scan")
    else:
        _print_warn("Mailbox scan failed")
        if graph_stderr.strip():
            for line in graph_stderr.strip().splitlines()[-5:]:
                _print_info(line)
        _write_graph_health(False, graph_stderr.strip()[:500], "graph-scan")

    if graph_stdout.strip():
        for line in graph_stdout.strip().splitlines()[-20:]:
            _print_info(line)

    report_json = _find_latest_graph_report()
    if report_json:
        files_read.append(str(report_json))
    report_json_arg = str(report_json) if report_json else ""

    if graph_ok and report_json_arg:
        _print_section("REFERRALPARTNER INTAKE", "📥")
        intake_script = TOOLS_DIR / "onboarding" / "referralpartner-intake-check.py"
        intake_args = ["--report-json", report_json_arg, "--repo-root", str(repo_root)]
        if args.dry_run:
            intake_args += ["--dry-run"]
        intake_ok, intake_stdout, intake_stderr = _run_script(intake_script, intake_args, "ReferralPartner intake")
        sub_results["referralpartner_intake"] = {
            "success": intake_ok,
            "error": intake_stderr.strip()[:300] if not intake_ok else "",
        }
        if intake_ok:
            _print_ok("ReferralPartner intake check complete")
        else:
            _print_warn(f"ReferralPartner intake: {intake_stderr.strip()[:200] or 'no detail'}")
        if intake_stdout.strip():
            for line in intake_stdout.strip().splitlines()[-15:]:
                _print_info(line)
    else:
        reason = "graph_scan_failed" if not graph_ok else "no_graph_report"
        sub_results["referralpartner_intake"] = {
            "success": False,
            "error": f"skipped: {reason}",
            "skipped": True,
            "reason": reason,
        }
        _print_warn(f"ReferralPartner intake skipped ({reason})")

    sub_results["email_filing"] = {"success": True, "error": "", "retired": True}

    sub_results["hearing_calendar"] = {"success": True, "error": "", "retired": True}
    sub_results["calendar_time_lint"] = {"success": True, "error": "", "retired": True}
    _print_info("Outlook hearing calendar sync and lint are retired; hearings live in the client viewer Calendar")

    counsel_followup_enabled = _counsel_followup_enabled(args)
    if args.skip_counsel_followup:
        sub_results["counsel_followup"] = {"success": True, "error": "", "skipped": True, "reason": "skip_flag"}
    elif not counsel_followup_enabled:
        sub_results["counsel_followup"] = {
            "success": True,
            "error": "",
            "skipped": True,
            "reason": "not_enabled",
        }
        _print_info("Counsel follow-up draft creation is opt-in; set --enable-counsel-followup to run it.")
    elif report_json_arg:
        _print_section("COUNSEL FOLLOW-UP", "📝")
        cf_script = TOOLS_DIR / "startup" / "startup_counsel_followup.py"
        cf_args = ["--report-json", report_json_arg, "--repo-root", str(repo_root)]
        if args.dry_run:
            cf_args += ["--dry-run"]
        else:
            cf_args += ["--allow-write"]

        ok, stdout, stderr = _run_script(cf_script, cf_args, "Counsel follow-up")
        sub_results["counsel_followup"] = {"success": ok, "error": stderr.strip()[:300] if not ok else ""}
        if ok:
            _print_ok("Counsel follow-up check complete")
        else:
            _print_warn(f"Counsel follow-up: {stderr.strip()[:200] or 'no detail'}")
        if stdout.strip():
            for line in stdout.strip().splitlines()[-10:]:
                _print_info(line)
    else:
        sub_results["counsel_followup"] = {
            "success": False,
            "error": "skipped: no_graph_report",
            "skipped": True,
            "reason": "no_graph_report",
        }
        _print_warn("Counsel follow-up skipped (no graph report)")

    sub_results["bundle_sync"] = {"success": True, "error": "", "retired": True}
    sub_results["todo_lint"] = {"success": True, "error": "", "retired": True}
    _print_info("Bundle → To Do sync and To Do lint are retired; Microsoft To Do is no longer used")


    client_statuses = _load_client_statuses()
    client_statuses, casework_excluded_hearings = _filter_background_casework_statuses(client_statuses, report_json)
    if casework_excluded_hearings:
        _print_warn(
            f"Excluded {len(casework_excluded_hearings)} hearing-watch client(s) from background casework."
        )
    tranches = _get_hearing_tranches(client_statuses, today)
    _print_hearing_tranches(tranches, today)

    run_end_utc = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    scorecard: Dict[str, Any] = {
        "run_utc": run_start_utc,
        "run_end_utc": run_end_utc,
        "auto": args.auto,
        "force": args.force,
        "dry_run": args.dry_run,
        "is_friday": is_friday,
        "runtime_label": runtime_label,
        "model_label": model_label,
        "graph_scan_success": graph_ok,
        "sub_results": sub_results,
        "hearing_tranches": {
            "same_day": len(tranches["same_day"]),
            "high": len(tranches["high"]),
            "normal": len(tranches["normal"]),
            "low": len(tranches["low"]),
        },
        "casework_excluded_hearings": casework_excluded_hearings,
        "files_read": files_read,
        "files_written": files_written,
    }

    if not args.dry_run:
        scorecard_path = _write_scorecard(scorecard)
        files_written.append(str(scorecard_path))
        scorecard["files_written"] = files_written
        if args.output_scorecard_path:
            Path(args.output_scorecard_path).write_text(str(scorecard_path))

        all_ok = graph_ok and all(v.get("success", True) for v in sub_results.values())
        _write_last_startup({
            "run_utc": run_start_utc,
            "success": all_ok,
            "cooldown_minutes": args.cooldown_minutes,
        })


    if not args.dry_run:
        try:
            sys.path.insert(0, str(TOOLS_DIR))
            from telemetry_sqlite import (
                run_maintenance, flush_telemetry_to_postgres,
                record_runtime_event, record_startup_scorecard,
            )

            record_runtime_event({
                "event_name": "startup_run",
                "timestamp": run_start_utc,
                "runtime_label": runtime_label,
                "model_label": model_label,
                "command": f"python tools/startup/startup_monitor.py{'  --auto' if args.auto else ''}{'  --force' if args.force else ''}",
                "files_read": files_read,
                "files_written": files_written,
                "metrics": {k: v.get("success", False) for k, v in sub_results.items()},
            })
            tranches = scorecard.get("hearing_tranches", {})
            record_startup_scorecard(str(scorecard_path), {
                **scorecard,
                "generated_at": scorecard.get("run_utc", ""),
                "same_day_candidates": tranches.get("same_day", 0),
            })

            run_maintenance()
            pg_conn = resolve_telemetry_flush_conn()
            if pg_conn:
                flush_result = flush_telemetry_to_postgres(pg_conn)
                if flush_result.get("error") or flush_result.get("row_errors"):
                    _print_warn(f"Telemetry flush to caseforge-clientdb: {flush_result.get('error') or ''} row_errors={flush_result.get('row_errors', 0)}")
            else:
                _print_warn(
                    "Telemetry flush to caseforge-clientdb skipped: no connection string in env or "
                    ".secrets/caseforge-env — telemetry will accumulate locally"
                )
        except Exception as exc:
            _print_warn(f"Telemetry maintenance error: {exc}")

    _print_section("STARTUP COMPLETE", "✅")
    passed = sum(1 for v in sub_results.values() if v.get("success"))
    total = len(sub_results)
    _print_info(f"{passed}/{total} sub-tasks succeeded")
    if not args.dry_run:
        _print_info(f"State: {LAST_STARTUP_STATE}")
        _print_info(f"Scorecard: {STARTUP_SCORECARD_DIR}")
    if args.dry_run:
        _print_info("DRY RUN — no state written")
    print()


if __name__ == "__main__":
    main()
