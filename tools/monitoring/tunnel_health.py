#!/usr/bin/env python3
"Consolidated health check for public/runtime tunnel services."

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools"))

import firm_profile
from monitoring.crash_loop_guard import parse_systemctl_show, run_command

DEFAULT_OUT = REPO_ROOT / "telemetry" / "tunnel-health.json"
WEB_DOMAIN = firm_profile.load_profile().web_domains[0]

VSCODE_CLI_BINARY = os.environ.get("CASEFORGE_VSCODE_CLI_PATH", "/usr/local/bin/code")

SYSTEMD_CHECKS = [
    {
        "name": "cloudflared",
        "scope": "system",
        "unit": "cloudflared.service",
        "required": False,
        "purpose": f"Cloudflare tunnel connector (native cloudflared.service); real public tunnels for {WEB_DOMAIN} run on production",
    },
    {
        "name": "mail_intake_webhook",
        "scope": "system",
        "unit": "idemili-mail-intake-azure-queue.service",
        "job_name": "mail-intake-classifier",
        "purpose": "VM-side Azure Queue bridge for Graph webhook notifications (replaced the local idemili-mail-intake-webhook.service receiver on 2026-07-13)",
    },
    {
        "name": "mail_intake_classifier",
        "scope": "system",
        "unit": "idemili-mail-intake-classifier.service",
        "job_name": "mail-intake-classifier",
        "purpose": "Mail-intake classifier and downstream job enqueuer",
    },
    {
        "name": "email_print_archive_worker",
        "scope": "system",
        "unit": "idemili-email-print-archive-worker.service",
        "job_name": "mail-intake-classifier",
        "purpose": "Queued email PDF print/archive worker",
    },
    {
        "name": "vscode_tunnel",
        "scope": "user",
        "unit": "code-tunnel.service",
        "required": False,
        "purpose": "VS Code remote tunnel service (per-machine amenity; not used on this box)",
    },
]

PORT_CHECKS = [
]

CLOUDFLARED_METRICS_PORT = 20242
CLOUDFLARED_READY_URL = f"http://127.0.0.1:{CLOUDFLARED_METRICS_PORT}/ready"

HTTP_CHECKS = [
]

PUBLIC_HTTP_CHECKS = [
]

ORIGIN_DOWN_CODES = frozenset({502, 503, 504, 521, 522, 523, 524, 530})

GATE_CODES = frozenset({401, 403})

REPAIR_COOLDOWN_SECONDS = 1800
REPAIR_STATE = REPO_ROOT / "telemetry" / "tunnel-health-repair-state.json"

CLOUDFLARED_REPAIR_COOLDOWN_SECONDS = REPAIR_COOLDOWN_SECONDS
CLOUDFLARED_REPAIR_STATE = REPAIR_STATE

ROUTE_ENV_CHECKS = [
    {
        "name": "mail_intake_graph_webhook",
        "url_env": "CASEFORGE_MAIL_INTAKE_WEBHOOK_URL",
        "client_state_env": "CASEFORGE_MAIL_INTAKE_WEBHOOK_CLIENT_STATE",
    },
    {
        "name": "email_print_archive_graph_webhook",
        "url_env": "CASEFORGE_EMAIL_PRINT_WEBHOOK_URL",
        "client_state_env": "CASEFORGE_GRAPH_WEBHOOK_CLIENT_STATE",
    },
    {
        "name": "calendar_finder_graph_webhook",
        "url_env": "CASEFORGE_CALENDAR_FINDER_WEBHOOK_URL",
        "client_state_env": "CASEFORGE_CALENDAR_FINDER_WEBHOOK_CLIENT_STATE",
    },
]


def utc_now_z() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def resolve_required(item: dict[str, Any]) -> bool:
    "Resolve whether a check is 'required' on this host."
    if "required" in item:
        return bool(item["required"])
    try:
        sys.path.insert(0, str(REPO_ROOT / "tools"))
        from clientdb_sql import is_active_host
    except Exception:
        return True

    job_name = item.get("job_name")
    if job_name:
        return bool(is_active_host(str(job_name)))
    any_jobs = item.get("required_if_any_job") or []
    return any(bool(is_active_host(str(job))) for job in any_jobs)


def check_systemd(item: dict[str, Any], timeout: float) -> dict[str, Any]:
    args = ["systemctl"]
    env = None
    if item["scope"] == "user":
        args.append("--user")
        env = os.environ.copy()
        runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        env.setdefault("XDG_RUNTIME_DIR", runtime_dir)
        bus_path = Path(runtime_dir) / "bus"
        if bus_path.exists():
            env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={bus_path}")
    args.extend(
        [
            "show",
            str(item["unit"]),
            "--property=LoadState,ActiveState,SubState,Result,ActiveEnterTimestamp",
            "--no-pager",
        ]
    )

    result = run_command(args, timeout, env=env)
    fields = parse_systemctl_show(result["stdout"])
    required = resolve_required(item)
    load_state = fields.get("LoadState", "")
    active_state = fields.get("ActiveState", "")
    sub_state = fields.get("SubState", "")

    expected_off = str(item.get("expected_off") or "")

    if expected_off and not result["timed_out"] and result["returncode"] == 0:
        if active_state in {"active", "activating", "reloading"}:
            status = "amber"
            detail = f"running but expected off: {expected_off} ({active_state}/{sub_state or 'unknown'})"
        else:
            state = "not installed" if load_state == "not-found" else (active_state or "inactive")
            status = "expected_off"
            detail = f"expected off: {expected_off} ({state})"
    elif result["timed_out"]:
        status = "red" if required else "amber"
        detail = "systemctl timed out"
    elif result["returncode"] != 0:
        status = "red" if required else "amber"
        detail = "systemctl failed"
    elif load_state == "not-found":
        status = "red" if required else "skipped"
        detail = "unit not found"
    elif active_state == "active":
        status = "green"
        detail = f"{active_state}/{sub_state}" if sub_state else active_state
    else:
        status = "red" if required else "amber"
        detail = f"{active_state or 'unknown'}/{sub_state or 'unknown'}"

    return {
        "name": item["name"],
        "kind": "systemd",
        "scope": item["scope"],
        "unit": item["unit"],
        "required": required,
        "status": status,
        "detail": detail,
        "purpose": item.get("purpose", ""),
        "active_enter_timestamp": fields.get("ActiveEnterTimestamp", ""),
        "result": fields.get("Result", ""),
        "expected_off": bool(expected_off),
    }


def expected_off_units() -> frozenset[str]:
    "Units this check reports as off on purpose. No repair path may start them."
    return frozenset(str(item["unit"]) for item in SYSTEMD_CHECKS if item.get("expected_off"))


def _systemd_timestamp_to_epoch(value: str, timeout: float) -> float | None:
    "Parse a systemctl `ActiveEnterTimestamp`-style string (e.g. 'Fri"
    value = (value or "").strip()
    if not value or value in ("n/a", "0"):
        return None
    result = run_command(["date", "-d", value, "+%s"], timeout)
    if result["returncode"] != 0:
        return None
    try:
        return float(result["stdout"].strip())
    except ValueError:
        return None


def vscode_cli_is_stale(
    active_enter_timestamp: str, timeout: float, binary_path: str = VSCODE_CLI_BINARY
) -> bool | None:
    "True if the code CLI binary on disk is newer than the running tunnel"
    try:
        binary_mtime = Path(binary_path).stat().st_mtime
    except OSError:
        return None
    start_epoch = _systemd_timestamp_to_epoch(active_enter_timestamp, timeout)
    if start_epoch is None:
        return None
    return binary_mtime > start_epoch


def apply_vscode_tunnel_repair(check: dict[str, Any], timeout: float, auto_repair: bool) -> dict[str, Any]:
    "Post-process the vscode_tunnel systemd check: detect the stale-binary"
    stale = vscode_cli_is_stale(check.get("active_enter_timestamp", ""), timeout)
    check["vscode_cli_stale"] = stale

    if check.get("status") == "skipped":
        return check

    needs_repair = check.get("status") != "green" or stale is True
    if not needs_repair or not auto_repair:
        return check

    now = dt.datetime.now(dt.timezone.utc).timestamp()
    remaining = _repair_cooldown_remaining(now, key="vscode_tunnel")
    if remaining > 0:
        check["repair"] = {
            "attempted": False,
            "ok": False,
            "detail": f"cooldown: {int(remaining)}s until the next automatic restart is allowed",
        }
        return check

    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from tunnel_alert import restart_service
    except Exception as exc:
        check["repair"] = {"attempted": True, "ok": False, "detail": f"could not import tunnel_alert: {exc}"}
        return check

    if check.get("expected_off") or "code-tunnel.service" in expected_off_units():
        check["repair"] = {"attempted": False, "ok": False, "detail": "expected off: never restarted"}
        return check

    _record_repair(now, key="vscode_tunnel")
    ok, detail = restart_service("code-tunnel.service", "user", timeout=max(timeout, 30.0))
    check["repair"] = {"attempted": True, "ok": ok, "detail": detail}
    if not ok:
        return check

    refreshed = check_systemd(
        {
            "name": "vscode_tunnel",
            "scope": "user",
            "unit": "code-tunnel.service",
            "required": True,
            "purpose": check.get("purpose", ""),
        },
        timeout,
    )
    refreshed["vscode_cli_stale"] = False
    refreshed["repair"] = check["repair"]
    return refreshed


def listening_ports(timeout: float) -> tuple[set[int], str]:
    result = run_command(["ss", "-ltnH"], timeout)
    if result["returncode"] != 0:
        return set(), (result["stderr"] or result["stdout"] or "ss failed").strip()

    ports: set[int] = set()
    for line in result["stdout"].splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        local = parts[3]
        try:
            port_text = local.rsplit(":", 1)[-1].strip("[]")
            ports.add(int(port_text))
        except ValueError:
            continue
    return ports, ""


def check_ports(timeout: float) -> list[dict[str, Any]]:
    ports, error = listening_ports(timeout)
    checks: list[dict[str, Any]] = []
    for item in PORT_CHECKS:
        required = bool(item.get("required"))
        port = int(item["port"])
        if error:
            status = "red" if required else "amber"
            detail = error
        elif port in ports:
            status = "green"
            detail = "listening"
        else:
            status = "red" if required else "amber"
            detail = "not listening"
        checks.append(
            {
                "name": item["name"],
                "kind": "tcp_port",
                "port": port,
                "required": required,
                "status": status,
                "detail": detail,
                "purpose": item.get("purpose", ""),
            }
        )
    return checks


def check_cloudflared_ready(timeout: float) -> dict[str, Any]:
    "Read cloudflared's own /ready endpoint, not just \"is a port open\"."
    request = urllib.request.Request(CLOUDFLARED_READY_URL, headers={"User-Agent": "caseforge-tunnel-health/1"})
    ready_connections: int | None = None
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status_code = int(response.status)
            body = response.read(400).decode("utf-8", errors="replace").strip()
    except urllib.error.HTTPError as exc:
        status_code = int(exc.code)
        try:
            body = exc.read(400).decode("utf-8", errors="replace").strip()
        except Exception:
            body = ""
    except Exception as exc:
        return {
            "name": "cloudflared_ready",
            "kind": "http",
            "url": CLOUDFLARED_READY_URL,
            "required": False,
            "status": "amber",
            "detail": f"unreachable: {type(exc).__name__}",
            "ready_connections": None,
            "purpose": "cloudflared connector readiness (edge connection count) on this host",
        }

    try:
        ready_connections = int(json.loads(body).get("readyConnections"))
    except Exception:
        ready_connections = None

    if status_code == 200 and (ready_connections is None or ready_connections > 0):
        status = "green"
        detail = f"HTTP 200, readyConnections={ready_connections}"
    else:
        status = "amber"
        detail = f"HTTP {status_code}, readyConnections={ready_connections}"

    return {
        "name": "cloudflared_ready",
        "kind": "http",
        "url": CLOUDFLARED_READY_URL,
        "required": False,
        "status": status,
        "detail": detail,
        "ready_connections": ready_connections,
        "purpose": "cloudflared connector readiness (edge connection count) on this host",
    }


def check_http(item: dict[str, Any], timeout: float) -> dict[str, Any]:
    required = bool(item.get("required"))
    request = urllib.request.Request(str(item["url"]), headers={"User-Agent": "caseforge-tunnel-health/1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status_code = int(response.status)
            body = response.read(120).decode("utf-8", errors="replace").strip()
        ok = 200 <= status_code < 300
        status = "green" if ok else ("red" if required else "amber")
        detail = f"HTTP {status_code}"
        if body:
            detail = f"{detail}: {body[:80]}"
    except urllib.error.HTTPError as exc:
        status = "red" if required else "amber"
        detail = f"HTTP {exc.code}"
    except Exception as exc:
        status = "red" if required else "amber"
        detail = type(exc).__name__

    return {
        "name": item["name"],
        "kind": "http",
        "url": item["url"],
        "required": required,
        "status": status,
        "detail": detail,
        "purpose": item.get("purpose", ""),
    }


BRAND_DIR = REPO_ROOT / "context" / "brand"


def picture_urls() -> list[tuple[str, str]]:
    "Every picture the emails link to: the `*-url.txt` files under context/brand/ (signature banner, access logo,"
    found: list[tuple[str, str]] = []
    for path in sorted(BRAND_DIR.glob("*-url.txt")):
        url = path.read_text(encoding="utf-8").strip()
        if url.startswith("https://"):
            found.append((path.name[: -len("-url.txt")], url))
    return found


def check_picture(name: str, url: str, timeout: float) -> dict[str, Any]:
    "One linked picture: 2xx and an image content type is green. A reply that is not an image is red: every email"
    base = {"name": f"picture_{name}", "kind": "picture", "url": url, "required": True,
            "purpose": "Picture linked from emails (logo Worker); a break loses it on every email already sent"}
    request = urllib.request.Request(url, headers={"User-Agent": "caseforge-tunnel-health/1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            code = int(response.status)
            ctype = str(response.headers.get("Content-Type", "")).split(";")[0].strip().lower()
    except urllib.error.HTTPError as exc:
        return {**base, "status": "red", "detail": f"HTTP {exc.code}"}
    except Exception as exc:
        return {**base, "status": "amber", "detail": f"unreachable: {type(exc).__name__}"}
    if 200 <= code < 300 and ctype.startswith("image/"):
        return {**base, "status": "green", "detail": f"HTTP {code} {ctype}"}
    return {**base, "status": "red", "detail": f"HTTP {code}, content type {ctype or 'none'}, not an image"}


def check_public_http(item: dict[str, Any], timeout: float) -> dict[str, Any]:
    "Probe a public URL through the Cloudflare edge and classify the result by"
    url = os.getenv(str(item.get("url_env", "")), "").strip() or str(item["url"])
    required = bool(item.get("required"))
    origin_down = False

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": "caseforge-tunnel-health/1"})
    try:
        with opener.open(request, timeout=timeout) as response:
            status_code = int(response.status)
    except urllib.error.HTTPError as exc:
        status_code = int(exc.code)
    except Exception as exc:
        return {
            "name": item["name"],
            "kind": "public_http",
            "url": url,
            "required": required,
            "status": "amber",
            "detail": f"unreachable: {type(exc).__name__}",
            "origin_down": False,
            "purpose": item.get("purpose", ""),
        }

    if 200 <= status_code < 400 or status_code in GATE_CODES:
        status = "green"
        detail = f"HTTP {status_code} (tunnel reached a live origin)"
    elif status_code in ORIGIN_DOWN_CODES:
        status = "red"
        origin_down = True
        detail = f"HTTP {status_code} (Cloudflare could not reach the origin)"
    else:
        status = "amber"
        detail = f"HTTP {status_code} (unexpected)"

    return {
        "name": item["name"],
        "kind": "public_http",
        "url": url,
        "required": required,
        "status": status,
        "detail": detail,
        "origin_down": origin_down,
        "purpose": item.get("purpose", ""),
    }


def _repair_cooldown_remaining(
    now: float,
    key: str = "cloudflared",
    cooldown_seconds: float = REPAIR_COOLDOWN_SECONDS,
    state_path: Path = REPAIR_STATE,
) -> float:
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from tunnel_alert import read_state
    except Exception:
        return 0.0
    last = read_state(state_path).get(f"{key}_last_repair_epoch")
    try:
        elapsed = now - float(last)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, cooldown_seconds - elapsed)


def _record_repair(now: float, key: str = "cloudflared", state_path: Path = REPAIR_STATE) -> None:
    "Record that a repair was ATTEMPTED. Callers must invoke this *before*"
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from tunnel_alert import read_state, write_state

        state = read_state(state_path)
        state[f"{key}_last_repair_epoch"] = now
        state[f"{key}_last_repair_utc"] = utc_now_z()
        state[f"{key}_repair_count"] = int(state.get(f"{key}_repair_count") or 0) + 1
        write_state(state_path, state)
    except Exception:
        return


def apply_cloudflared_repair(
    check: dict[str, Any],
    ready: dict[str, Any] | None,
    timeout: float,
    auto_repair: bool,
) -> dict[str, Any]:
    "Restart ``cloudflared.service`` when it is down or wedged, with --auto-repair only."
    if check.get("status") == "skipped":
        return check
    zero_edge = bool(ready) and ready.get("status") == "amber" and ready.get("ready_connections") == 0
    needs_repair = check.get("status") != "green" or zero_edge
    if not needs_repair or not auto_repair:
        return check

    unit = str(check.get("unit") or "cloudflared.service")
    enabled = run_command(["systemctl", "is-enabled", unit], timeout)
    if enabled["returncode"] != 0 or enabled["stdout"].strip() != "enabled":
        check["repair"] = {"attempted": False, "ok": False, "detail": "unit not enabled: never restarted"}
        return check

    now = dt.datetime.now(dt.timezone.utc).timestamp()
    remaining = _repair_cooldown_remaining(now, key="cloudflared")
    if remaining > 0:
        check["repair"] = {
            "attempted": False,
            "ok": False,
            "detail": f"cooldown: {int(remaining)}s until the next automatic restart is allowed",
        }
        return check

    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from tunnel_alert import restart_service
    except Exception as exc:
        check["repair"] = {"attempted": True, "ok": False, "detail": f"could not import tunnel_alert: {exc}"}
        return check

    _record_repair(now, key="cloudflared")
    ok, detail = restart_service(unit, "system", timeout=max(timeout, 30.0))
    check["repair"] = {"attempted": True, "ok": ok, "detail": detail}
    return check


def annotate_cloudflared_wedged(
    check: dict[str, Any], checks_so_far: list[dict[str, Any]]
) -> dict[str, Any]:
    "Detect the wedged-tunnel signature and annotate it. Detection only --"
    public = next((c for c in checks_so_far if c.get("name") == "caseforge_chat_public_route"), None)
    local_ok = any(
        c.get("name") in {"caseforge_chat", "caseforge_chat_streamlit_health"} and c.get("status") == "green"
        for c in checks_so_far
    )
    wedged = bool(public and public.get("origin_down") and local_ok)
    check["tunnel_wedged"] = wedged
    if wedged:
        check["detail"] = f"{check.get('detail', '')}; public route down while origin is healthy".lstrip("; ")
    return check


def route_env_summary() -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for item in ROUTE_ENV_CHECKS:
        raw_url = os.getenv(str(item["url_env"]), "").strip()
        raw_state = os.getenv(str(item["client_state_env"]), "").strip()
        parsed = urlparse(raw_url) if raw_url else None
        summaries.append(
            {
                "name": item["name"],
                "url_env": item["url_env"],
                "client_state_env": item["client_state_env"],
                "url_configured": bool(raw_url),
                "client_state_configured": bool(raw_state),
                "public_host": parsed.hostname if parsed else "",
                "scheme": parsed.scheme if parsed else "",
                "path_configured": bool(parsed and parsed.path and parsed.path != "/"),
            }
        )
    return summaries


def graph_subscription_summary() -> dict[str, Any]:
    "Reconcile the configured route env vars against live Graph subscriptions."
    summary: dict[str, Any] = {
        "checked": False,
        "error": "",
        "live_subscription_hosts": [],
        "routes": [],
    }
    try:
        import argparse as _argparse
        import sys as _sys

        tools_dir = str(Path(__file__).resolve().parent.parent)
        if tools_dir not in _sys.path:
            _sys.path.insert(0, tools_dir)
        import mail_attachments as referralpartner_core

        client = referralpartner_core.make_mail_client(_argparse.Namespace())
        subscriptions = referralpartner_core.list_subscriptions(client)
    except Exception as exc:
        summary["error"] = type(exc).__name__
        return summary

    live_hosts: set[str] = set()
    for item in subscriptions:
        parsed = urlparse(str(item.get("notificationUrl") or ""))
        if parsed.hostname:
            live_hosts.add(parsed.hostname.lower())

    summary["checked"] = True
    summary["live_subscription_count"] = len(subscriptions)
    summary["live_subscription_hosts"] = sorted(live_hosts)
    for item in route_env_summary():
        if not item["url_configured"]:
            continue
        host = str(item["public_host"] or "").lower()
        summary["routes"].append(
            {
                "name": item["name"],
                "public_host": host,
                "has_live_subscription": host in live_hosts,
            }
        )
    return summary


def print_subscription_reconciliation(summary: dict[str, Any]) -> None:
    if not summary.get("checked"):
        reason = summary.get("error") or "not checked"
        print(f"live Graph subscriptions: not verified ({reason})")
        return
    count = summary.get("live_subscription_count", 0)
    print(f"live Graph subscriptions: {count}")
    for route in summary.get("routes", []):
        if route["has_live_subscription"]:
            print(f"- {route['name']}: LIVE (a subscription delivers to {route['public_host']})")
        else:
            print(
                f"- {route['name']}: configured but UNUSED -- no live subscription "
                f"delivers to {route['public_host']}"
            )


def overall_status(checks: list[dict[str, Any]]) -> str:
    required = [item for item in checks if item.get("required")]
    if any(item["status"] == "red" for item in required):
        return "red"
    if any(item["status"] == "amber" for item in required):
        return "amber"
    if any(item["status"] == "red" for item in checks):
        return "amber"
    if any(item["status"] == "amber" for item in checks):
        return "amber"
    return "green"


def build_payload(
    timeout: float,
    skip_http: bool,
    auto_repair: bool = False,
    check_subscriptions: bool = False,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    for item in SYSTEMD_CHECKS:
        result = check_systemd(item, timeout)
        if item["name"] == "vscode_tunnel":
            result = apply_vscode_tunnel_repair(result, timeout, auto_repair)
        checks.append(result)
    checks.extend(check_ports(timeout))
    if not skip_http:
        checks.append(check_cloudflared_ready(timeout))
        for item in HTTP_CHECKS:
            checks.append(check_http(item, timeout))
        for item in PUBLIC_HTTP_CHECKS:
            checks.append(check_public_http(item, timeout))
        for pic_name, pic_url in picture_urls():
            checks.append(check_picture(pic_name, pic_url, timeout))

    for index, item in enumerate(checks):
        if item.get("name") == "cloudflared":
            ready = next((c for c in checks if c.get("name") == "cloudflared_ready"), None)
            checks[index] = apply_cloudflared_repair(item, ready, timeout, auto_repair)
            break

    if not skip_http:
        for index, item in enumerate(checks):
            if item.get("name") == "cloudflared":
                checks[index] = annotate_cloudflared_wedged(item, checks)
                break

    counts: dict[str, int] = {"green": 0, "amber": 0, "red": 0, "skipped": 0, "expected_off": 0}
    for item in checks:
        counts[item["status"]] = counts.get(item["status"], 0) + 1

    return {
        "schema": "caseforge.tunnel-health.v1",
        "timestamp_utc": utc_now_z(),
        "overall": overall_status(checks),
        "counts": counts,
        "checks": checks,
        "route_environment": route_env_summary(),
        "graph_subscriptions": (
            graph_subscription_summary() if check_subscriptions else {"checked": False, "error": "not requested"}
        ),
        "notes": [
            "This check intentionally avoids `code tunnel status` because that CLI can hang while the service remains healthy.",
            "Webhook URL paths and client-state values are reported only as configured/not configured, never as raw values.",
            "vscode_tunnel: vscode_cli_stale flags a running-but-outdated CLI binary (self-updated in place); "
            "with --auto-repair the service is restarted automatically and a `repair` field is added to that check.",
            "caseforge_chat_public_route probes the path *through* the tunnel. A 302 is healthy (Cloudflare Access "
            "redirects unauthenticated probes to its login gate); 502/521/523/530 mean the edge could not reach "
            "the origin.",
            "cloudflared: tunnel_wedged is true when the public route is origin-down while the local origin is "
            "green -- reported only. With --auto-repair the native cloudflared.service is restarted when it is "
            "down, or up with zero edge connections, but only if the unit is enabled and outside the cooldown; "
            "a `repair` field is added to that check.",
            "expected_off: a unit that is off on purpose (retired on purpose; reported, never repaired). "
            "Off or not installed is healthy and counts as neither red nor amber; running again is amber. "
            "--auto-repair never restarts one.",
            "cloudflared_ready: reads cloudflared's own /ready endpoint "
            f"(127.0.0.1:{CLOUDFLARED_METRICS_PORT}) and reports readyConnections -- 200 with connections is "
            "healthy, 503 means the process is up with no edge connections. Amber when no connector runs here.",
        ],
    }


def safe_relative(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def write_payload(payload: dict[str, Any], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def record_telemetry(payload: dict[str, Any], out_path: Path | None) -> None:
    try:
        sys.path.insert(0, str(REPO_ROOT / "tools"))
        from telemetry_sqlite import record_runtime_event, record_state_snapshot

        files_written = [safe_relative(out_path)] if out_path else []
        record_runtime_event(
            {
                "timestamp": payload["timestamp_utc"],
                "event_name": "tunnel-health",
                "runtime_label": os.getenv("CASEFORGE_RUNTIME_LABEL", ""),
                "model_label": os.getenv("CASEFORGE_MODEL_LABEL", ""),
                "command": "tools/monitoring/tunnel_health.py",
                "files_read": [],
                "files_written": files_written,
                "sections_skipped": [],
                "metrics": {
                    "overall": payload["overall"],
                    "green": payload["counts"].get("green", 0),
                    "amber": payload["counts"].get("amber", 0),
                    "red": payload["counts"].get("red", 0),
                    "skipped": payload["counts"].get("skipped", 0),
                },
            }
        )
        if out_path and _snapshot_is_worth_recording(payload):
            record_state_snapshot("tunnel_health", safe_relative(out_path), payload, observed_utc=payload["timestamp_utc"])
    except Exception:
        return


_SNAPSHOT_HEARTBEAT_SECONDS = 6 * 60 * 60


def _health_fingerprint(payload: dict[str, Any]) -> str:
    "The part of a health payload that actually carries news."
    routes = payload.get("routes")
    if isinstance(routes, dict):
        route_state = {str(k): str((v or {}).get("state", "")) for k, v in sorted(routes.items())}
    elif isinstance(routes, list):
        route_state = {str(r.get("name", i)): str(r.get("state", "")) for i, r in enumerate(routes)}
    else:
        route_state = {}
    return json.dumps(
        {"overall": str(payload.get("overall", "")), "counts": payload.get("counts", {}), "routes": route_state},
        sort_keys=True,
    )


def _snapshot_is_worth_recording(payload: dict[str, Any]) -> bool:
    "Record state changes, plus a periodic beat proving the check still runs."
    try:
        from telemetry_sqlite import latest_state_snapshot
    except Exception:
        return True

    try:
        previous = latest_state_snapshot("tunnel_health")
    except Exception:
        return True
    if not previous:
        return True

    if _health_fingerprint(previous.get("payload") or {}) != _health_fingerprint(payload):
        return True

    previous_seen = str(previous.get("observed_utc") or "")
    try:
        last = dt.datetime.fromisoformat(previous_seen.replace("Z", "+00:00"))
        now = dt.datetime.fromisoformat(str(payload["timestamp_utc"]).replace("Z", "+00:00"))
    except (ValueError, KeyError):
        return True
    return (now - last).total_seconds() >= _SNAPSHOT_HEARTBEAT_SECONDS


def print_human(payload: dict[str, Any], out_path: Path | None) -> None:
    print(f"overall: {payload['overall']}")
    if out_path:
        print(f"wrote: {safe_relative(out_path)}")
    for item in payload["checks"]:
        required = "required" if item.get("required") else "optional"
        target = item.get("unit") or item.get("port") or item.get("url")
        print(f"{item['status']:7} {item['name']} ({required}) {target}: {item['detail']}")
        if item.get("repair"):
            repair = item["repair"]
            print(f"        repair: ok={repair['ok']} {repair['detail']}")

    configured_routes = [item for item in payload["route_environment"] if item["url_configured"]]
    if configured_routes:
        print("webhook routes configured in the environment")
        print("  (env vars only -- says nothing about whether a Graph")
        print("   subscription uses them; add --check-subscriptions for that):")
        for item in configured_routes:
            state = "client-state set" if item["client_state_configured"] else "client-state missing"
            host = item["public_host"] or "host unknown"
            path = "path set" if item["path_configured"] else "path missing"
            print(f"- {item['name']}: {item['scheme']}://{host} ({path}, {state})")

    subs = payload.get("graph_subscriptions")
    if isinstance(subs, dict):
        print_subscription_reconciliation(subs)


def _bootstrap_caseforge_env() -> None:
    "Load `.secrets/caseforge-env` into this process if the shell did not."
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from env_bootstrap import load_repo_secrets

        load_repo_secrets()
    except Exception:
        pass

def parse_args() -> argparse.Namespace:
    _bootstrap_caseforge_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="JSON state output path.")
    parser.add_argument("--no-write", action="store_true", help="Do not write JSON state or telemetry.")
    parser.add_argument("--json", action="store_true", help="Print full JSON payload to stdout.")
    parser.add_argument("--skip-http", action="store_true", help="Skip local HTTP health checks.")
    parser.add_argument("--timeout", type=float, default=4.0, help="Per-check timeout in seconds.")
    parser.add_argument("--fail-on-red", action="store_true", help="Exit 2 when any required check is red.")
    parser.add_argument(
        "--auto-repair",
        action="store_true",
        help="Restart code-tunnel.service when it's down or its CLI binary has gone stale in place "
        "(self-updated after the service started), and cloudflared.service when it's down or the public "
        "route is 502 while the local origin is healthy. Off by default so manual/inspection runs never "
        "have side effects; the cron/timer invocation opts in explicitly.",
    )
    parser.add_argument(
        "--check-subscriptions",
        action="store_true",
        help=(
            "Also list live Graph subscriptions and report which configured webhook routes "
            "actually have one. Needs Graph credentials and a network round trip, so it is off "
            "by default and is not used by the five-minute timer. Without it, the route list "
            "reflects environment variables only."
        ),
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    out_path = None if args.no_write else Path(args.out)
    payload = build_payload(
        timeout=max(args.timeout, 1.0),
        skip_http=bool(args.skip_http),
        auto_repair=bool(args.auto_repair),
        check_subscriptions=bool(args.check_subscriptions),
    )

    if out_path:
        write_payload(payload, out_path)
        record_telemetry(payload, out_path)

    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print_human(payload, out_path)

    if args.fail_on_red and payload["overall"] == "red":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
