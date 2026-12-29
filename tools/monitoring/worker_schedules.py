#!/usr/bin/env python3
"Every schedule of ours on this box: systemd timers (system or user, Ubuntu's own only when failing) and the root crontab."
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from atomic_json import atomic_write_json

REPO_ROOT = Path(__file__).resolve().parents[2]
OVERDUE_FACTOR = 2.5
OUR_PREFIXES = ("ikenga-", "ikoro-", "idemili-", "ndichie-", "esign-", "amadioha-", "ngene-", "misc-", "caseforge-", "ops-supervisor")
ALSO_WATCHED = ("clamav-freshclam-once",)
Runner = Callable[[list[str]], str]


def run_cmd(argv: list[str]) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False).stdout


def _iso(us: int | float | None) -> str:
    if not us or us <= 0:
        return ""
    return dt.datetime.fromtimestamp(us / 1_000_000, dt.timezone.utc).isoformat(timespec="seconds")


def parse_list_timers(text: str) -> list[dict]:
    "``systemctl list-timers --all --output=json`` as rows (empty on unparseable input)."
    try:
        data = json.loads(text)
    except ValueError:
        return []
    return [r for r in data if isinstance(r, dict) and r.get("unit")] if isinstance(data, list) else []


def parse_show(text: str) -> dict[str, dict[str, str]]:
    "``systemctl show -p ... a b`` output (blocks split by blank lines, ``Id=`` leads) by unit id."
    out: dict[str, dict[str, str]] = {}
    for block in re.split(r"\n\s*\n", text.strip()):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if props.get("Id"):
            out[props["Id"]] = props
    return out


def schedule_text(timers_calendar: str, timers_monotonic: str) -> str:
    parts = re.findall(r"On\w+=[^;}]+", timers_calendar or "") + re.findall(r"On\w+=[^;}]+", timers_monotonic or "")
    return ", ".join(p.strip() for p in parts) or "n/a"


def last_result(props: dict[str, str]) -> str:
    "success, failed, or empty when the service has not run since boot."
    result = props.get("Result", "")
    status = props.get("ExecMainStatus", "")
    if props.get("ActiveState") == "failed" or (result and result not in ("success", "")) or status not in ("", "0"):
        return "failed"
    if props.get("ExecMainExitTimestampMonotonic", "0") in ("0", "") and props.get("ActiveState") != "active":
        return ""
    return "success"


def is_ours(name: str) -> bool:
    return name.startswith(OUR_PREFIXES) or name in ALSO_WATCHED


def worth_listing(row: dict) -> bool:
    "Our timers always; any other system timer only when it has failed or is overdue."
    return row.get("kind") != "timer" or is_ours(str(row.get("name") or "")) or row.get("last_result") == "failed" or bool(row.get("overdue"))


def is_overdue(last_run: dt.datetime | None, period_seconds: float | None, now: dt.datetime) -> bool:
    if last_run is None or not period_seconds or period_seconds <= 0:
        return False
    return (now - last_run).total_seconds() > OVERDUE_FACTOR * period_seconds


def timer_rows(list_json: str, show_text: str, now: dt.datetime) -> list[dict]:
    shown = parse_show(show_text)
    rows = []
    for t in parse_list_timers(list_json):
        unit, service = str(t["unit"]), str(t.get("activates") or "")
        last_us, next_us = t.get("last") or 0, t.get("next") or 0
        period = (next_us - last_us) / 1_000_000 if last_us and next_us and next_us > last_us else None
        svc, tim = shown.get(service, {}), shown.get(unit, {})
        last_run = dt.datetime.fromtimestamp(last_us / 1_000_000, dt.timezone.utc) if last_us else None
        rows.append(
            {
                "name": re.sub(r"\.timer$", "", unit),
                "kind": "timer",
                "description": (svc.get("Description") or tim.get("Description") or "").strip(),
                "schedule": schedule_text(tim.get("TimersCalendar", ""), tim.get("TimersMonotonic", "")),
                "last_run": _iso(last_us),
                "last_result": last_result(svc) if last_us else "",
                "next_run": _iso(next_us),
                "period_seconds": period,
                "overdue": is_overdue(last_run, period, now),
            }
        )
    return rows


def cron_period_seconds(spec: str) -> float | None:
    f = spec.split()
    if len(f) != 5:
        return None
    minute, hour, dom, mon, dow = f
    m = re.fullmatch(r"\*/(\d+)", minute)
    if m and hour == dom == mon == dow == "*":
        return int(m.group(1)) * 60.0
    if re.fullmatch(r"\d+", minute) and hour == "*" and dom == mon == dow == "*":
        return 3600.0
    if re.fullmatch(r"\d+", minute) and re.fullmatch(r"\d+", hour) and dom == mon == "*":
        return 86400.0 if dow == "*" else (7 * 86400.0 if re.fullmatch(r"\d", dow) else None)
    return None


def parse_crontab(text: str) -> list[dict]:
    "Crontab lines as rows; an ``#Ansible: <name>`` comment names the line that follows it."
    rows, pending = [], ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            m = re.match(r"#\s*Ansible:\s*(.+)", line)
            pending = m.group(1).strip() if m else ""
            continue
        parts = line.split(None, 5)
        if len(parts) < 6 or "=" in parts[0]:
            continue
        spec, command = " ".join(parts[:5]), parts[5]
        rows.append(
            {
                "name": pending or Path(command.split()[0]).name,
                "kind": "cron",
                "description": command[:120],
                "schedule": spec,
                "last_run": "",
                "last_result": "",
                "next_run": "",
                "period_seconds": cron_period_seconds(spec),
                "overdue": False,
            }
        )
        pending = ""
    return rows


def collect(user: bool = False, runner: Runner = run_cmd, now: dt.datetime | None = None) -> list[dict]:
    now = now or dt.datetime.now(dt.timezone.utc)
    scope = ["--user"] if user else []
    list_json = runner(["systemctl", *scope, "list-timers", "--all", "--output=json"])
    units = [u for t in parse_list_timers(list_json) for u in (t["unit"], t.get("activates") or "") if u]
    show = runner(["systemctl", *scope, "show", "-p", "Id,Description,Result,ExecMainStatus,ActiveState,ExecMainExitTimestampMonotonic,TimersCalendar,TimersMonotonic", *units]) if units else ""
    rows = timer_rows(list_json, show, now)
    if not user:
        rows = [r for r in rows if worth_listing(r)]
        rows += parse_crontab(runner(["crontab", "-l"]))
    return rows


def snapshot(box: str, rows: list[dict], now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    return {"box": box, "generated_at": now.isoformat(timespec="seconds"), "rows": rows}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--box", choices=("dev", "prod"), required=True)
    ap.add_argument("--user", action="store_true", help="user timers (the dev box)")
    args = ap.parse_args(argv)
    atomic_write_json(REPO_ROOT / "telemetry" / f"schedules-{args.box}.json", snapshot(args.box, collect(user=args.user)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
