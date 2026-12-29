#!/usr/bin/env python3
"host_heartbeat.py -- production's external dead-man's switch, on hosted healthchecks.io."
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_watch

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ENV_FILE = REPO_ROOT / ".secrets" / "caseforge-env"
BASE_VAR = "CASEFORGE_HEALTHCHECKS_IO_PING_BASE"
PRESSURE_DIR = Path("/proc/pressure")
MEMINFO = Path("/proc/meminfo")
PING_TIMEOUT_SECONDS = 10

OOM_STATE = "heartbeat-oom"
OOM_MAX_LOOKBACK_SECONDS = 3600

ALIVE_SLUG = "production-alive"
HEALTH_SLUG = "production-health"

DEFAULT_LIMITS = {
    "cpu_some_avg300": 60.0,
    "mem_some_avg60": 25.0,
    "mem_full_avg60": 5.0,
    "io_full_avg60": 30.0,
    "mem_available_pct_min": 8.0,
}

CHECKS = [
    {
        "name": "production alive (dead-man's switch)",
        "slug": ALIVE_SLUG,
        "tags": "production deadman",
        "timeout": 120,
        "grace": 180,
        "desc": (
            "production pings this every minute. No ping for about five minutes means production is down, "
            "unreachable, or too stalled to run a one-line job. Check the production server control "
            "panel first, then try SSH over Tailscale."
        ),
    },
    {
        "name": "production healthy (load, memory, disk)",
        "slug": HEALTH_SLUG,
        "tags": "production load",
        "timeout": 300,
        "grace": 300,
        "desc": (
            "production pings this every five minutes with load numbers. A fail ping means production is up "
            "but under stall pressure (CPU, memory or IO pressure, or low available memory) or a process was "
            "OOM-killed; the message says which and names the killed processes. No ping at all for ten minutes also alerts."
        ),
    },
]


def ping_base(env: dict[str, str] | None = None, env_file: Path | None = None) -> str:
    "The ping base URL, or \"\" if it is not configured. Reads only ``BASE_VAR``. ``env_file`` is looked up at"
    env = os.environ if env is None else env
    env_file = ENV_FILE if env_file is None else env_file
    value = env.get(BASE_VAR, "").strip()
    if value:
        return value.rstrip("/")
    try:
        text = env_file.read_text(encoding="utf-8")
    except OSError:
        return ""
    match = re.search(rf"^export {BASE_VAR}='((?:[^']|'\\'')*)'\s*$", text, re.M)
    return match.group(1).replace("'\\''", "'").strip().rstrip("/") if match else ""


def read_psi(directory: Path = PRESSURE_DIR) -> dict[str, dict[str, dict[str, float]]]:
    "``{\"cpu\": {\"some\": {\"avg10\": 0.1, \"avg60\": ..., \"avg300\": ...}, \"full\": {...}}, ...}``."
    out: dict[str, dict[str, dict[str, float]]] = {}
    for resource in ("cpu", "memory", "io"):
        try:
            lines = (directory / resource).read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        kinds: dict[str, dict[str, float]] = {}
        for line in lines:
            parts = line.split()
            if not parts:
                continue
            fields = {}
            for item in parts[1:]:
                key, _, raw = item.partition("=")
                if key.startswith("avg"):
                    try:
                        fields[key] = float(raw)
                    except ValueError:
                        pass
            kinds[parts[0]] = fields
        out[resource] = kinds
    return out


def mem_available_pct(text: str) -> float | None:
    total = re.search(r"^MemTotal:\s+(\d+)", text, re.M)
    avail = re.search(r"^MemAvailable:\s+(\d+)", text, re.M)
    if not total or not avail or int(total.group(1)) == 0:
        return None
    return 100.0 * int(avail.group(1)) / int(total.group(1))


def limits_from_env(env: dict[str, str] | None = None) -> dict[str, float]:
    env = os.environ if env is None else env
    limits = dict(DEFAULT_LIMITS)
    for name in limits:
        raw = env.get(f"CASEFORGE_HOST_HEALTH_{name.upper()}", "").strip()
        if raw:
            try:
                limits[name] = float(raw)
            except ValueError:
                pass
    return limits


def _pressure(psi: dict, resource: str, kind: str, window: str) -> float | None:
    return psi.get(resource, {}).get(kind, {}).get(window)


def breaches(psi: dict, mem_pct: float | None, limits: dict[str, float]) -> list[str]:
    "Human-readable reasons the box is stalling; empty when healthy."
    found: list[str] = []
    checks = (
        ("cpu_some_avg300", "cpu", "some", "avg300", "CPU pressure (5 min)"),
        ("mem_some_avg60", "memory", "some", "avg60", "memory pressure (1 min)"),
        ("mem_full_avg60", "memory", "full", "avg60", "memory stall, all tasks (1 min)"),
        ("io_full_avg60", "io", "full", "avg60", "IO stall, all tasks (1 min)"),
    )
    for limit_name, resource, kind, window, label in checks:
        value = _pressure(psi, resource, kind, window)
        if value is not None and value >= limits[limit_name]:
            found.append(f"{label} {value:.1f}% >= {limits[limit_name]:g}%")
    if mem_pct is not None and mem_pct < limits["mem_available_pct_min"]:
        found.append(f"available memory {mem_pct:.1f}% < {limits['mem_available_pct_min']:g}%")
    return found


def summary(psi: dict, mem_pct: float | None, load: tuple[float, float, float], cores: int) -> str:
    def p(resource: str, kind: str, window: str) -> str:
        value = _pressure(psi, resource, kind, window)
        return "n/a" if value is None else f"{value:.1f}"

    mem = "n/a" if mem_pct is None else f"{mem_pct:.0f}%"
    return (
        f"load {load[0]:.2f}/{cores} cores | cpu300 {p('cpu', 'some', 'avg300')} | "
        f"mem60 {p('memory', 'some', 'avg60')}/{p('memory', 'full', 'avg60')} | "
        f"io60 {p('io', 'full', 'avg60')} | memavail {mem}"
    )


def _post(url: str, message: str) -> bool:
    try:
        req = urllib.request.Request(url, data=message.encode("utf-8"), method="POST")
        with urllib.request.urlopen(req, timeout=PING_TIMEOUT_SECONDS):
            return True
    except Exception:
        return False


def send(base: str, slug: str, *, fail: bool, message: str, tries: int = 1) -> bool:
    url = f"{base}/{slug}{'/fail' if fail else ''}"
    for attempt in range(tries):
        if _post(url, message):
            return True
        if attempt + 1 < tries:
            time.sleep(2)
    return False


def run_alive(base: str, *, dry_run: bool = False) -> int:
    if dry_run:
        print(f"alive: would ping {ALIVE_SLUG}")
        return 0
    return 0 if send(base, ALIVE_SLUG, fail=False, message="alive") else 1


def oom_reasons(now: float) -> list[str]:
    "One reason when the kernel or earlyoom killed anything since the last scan, naming the processes."
    since = max(float(host_watch.load_state(OOM_STATE).get("last_scan") or now - 300), now - OOM_MAX_LOOKBACK_SECONDS)
    kills = host_watch.oom_events_since(since)
    if not kills:
        return []
    killed = host_watch.oom_victims_since(since)
    return [f"OOM kill: {kills} event(s)" + (f" ({', '.join(killed)})" if killed else "")]


def run_health(base: str, *, dry_run: bool = False, psi_dir: Path = PRESSURE_DIR, meminfo: Path = MEMINFO) -> int:
    psi = read_psi(psi_dir)
    try:
        mem_pct = mem_available_pct(meminfo.read_text(encoding="utf-8"))
    except OSError:
        mem_pct = None
    reasons = breaches(psi, mem_pct, limits_from_env())
    now = time.time()
    reasons += oom_reasons(now)
    text = summary(psi, mem_pct, os.getloadavg(), os.cpu_count() or 1)
    if reasons:
        text = "STALLING: " + "; ".join(reasons) + " | " + text
    if dry_run:
        print(f"health: {'FAIL' if reasons else 'ok'} -- {text}")
        return 0
    if not send(base, HEALTH_SLUG, fail=bool(reasons), message=text, tries=3):
        return 1
    host_watch.save_state(OOM_STATE, {"last_scan": now})
    return 0


def _api_post(body: dict, key: str) -> dict:
    req = urllib.request.Request(
        "https://healthchecks.io/api/v3/checks/",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"X-Api-Key": key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.load(response)


def ensure_checks(key: str) -> int:
    for check in CHECKS:
        result = _api_post({**check, "channels": "*", "unique": ["slug"]}, key)
        print(f"{result.get('slug')}: status={result.get('status')} timeout={result.get('timeout')}s grace={result.get('grace')}s")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("mode", choices=("alive", "health", "ensure-checks"))
    parser.add_argument("--dry-run", action="store_true", help="alive/health: print the decision, send nothing")
    args = parser.parse_args(argv)
    if args.mode == "ensure-checks":
        key = os.environ.get("HC_API_KEY", "").strip()
        if not key:
            print("ensure-checks needs HC_API_KEY in the environment", file=sys.stderr)
            return 2
        return ensure_checks(key)
    base = ping_base()
    if not base and not args.dry_run:
        print(f"{BASE_VAR} is not set and not in {ENV_FILE}", file=sys.stderr)
        return 2
    return run_alive(base, dry_run=args.dry_run) if args.mode == "alive" else run_health(base, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
