#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from atomic_json import atomic_write_json
import container_health_alert

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = REPO_ROOT / "telemetry" / "service-state.json"
HTTP_TIMEOUT_SECONDS = 5

PROBES: dict[str, list[tuple[str, str, str]]] = {
    "pg": [("unit", "postgresql@16-main", "the client database service")],
    "crm": [("unit", "caseforge-client-viewer", "the CRM service")],
    "sign": [
        ("container", "documenso-documenso-1", "the signing application"),
        ("container", "documenso-seaweedfs-1", "the signing file store"),
    ],
    "tunnel": [
        ("unit", "cloudflared", "the Cloudflare tunnel service"),
        ("http", "http://127.0.0.1:20242/ready", "the tunnel's own readiness check"),
    ],
    "glitch": [("http", "http://127.0.0.1:8140/_health/", "the error log's health page")],
}

Prober = Callable[[str, str], dict]


def http_status(url: str) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT_SECONDS) as resp:
            ok = 200 <= resp.status < 300
            return {"exists": True, "healthy": ok, "detail": f"http {resp.status}"}
    except urllib.error.HTTPError as exc:
        return {"exists": True, "healthy": False, "detail": f"http {exc.code}"}
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return {"exists": False, "healthy": False, "detail": f"no answer ({type(exc).__name__})"}


def run_probe(kind: str, target: str) -> dict:
    if kind == "unit":
        return container_health_alert.unit_status(target)
    if kind == "container":
        return container_health_alert.container_status(target)
    return http_status(target)


def judge(service: str, probes: list[tuple[str, str, str]], prober: Prober) -> tuple[str, str]:
    problems: list[str] = []
    for kind, target, what in probes:
        try:
            result = prober(kind, target)
        except Exception as exc:
            return "unknown", f"Could not check {what} ({type(exc).__name__})."
        if not result.get("healthy"):
            gone = "is not running at all" if not result.get("exists") else "is not healthy"
            problems.append(f"{what[0].upper() + what[1:]} {gone} ({result.get('detail', 'no detail')}).")
    return ("down", " ".join(problems)) if problems else ("up", "")


def collect(prev: dict | None = None, now: dt.datetime | None = None, prober: Prober = run_probe) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    before = (prev or {}).get("services") if isinstance(prev, dict) else None
    services: dict[str, dict] = {}
    for service, probes in PROBES.items():
        state, reason = judge(service, probes, prober)
        old = before.get(service) if isinstance(before, dict) else None
        since = old.get("since") if isinstance(old, dict) and old.get("state") == state and old.get("since") else stamp
        services[service] = {"state": state, "reason": reason, "since": since}
    return {"schema": 1, "box": "prod", "generated_at": stamp, "services": services}


def main() -> int:
    try:
        prev = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        prev = None
    snapshot = collect(prev)
    atomic_write_json(SNAPSHOT, snapshot)
    down = [k for k, v in snapshot["services"].items() if v["state"] == "down"]
    print("down: " + ", ".join(down) if down else "all probed services up or unknown")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
