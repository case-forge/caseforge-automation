#!/usr/bin/env python3
"job_rollup.py -- one Healthchecks check per group of jobs, from the jobs' own stamps."
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_heartbeat
import job_stamp

REPO_ROOT = Path(__file__).resolve().parents[2]
REGISTRY = REPO_ROOT / "runtime-data" / "job-groups.csv"
SINCE_FILE = "_rollup_since"
MESSAGE_LIMIT = 900
CHECK_TIMEOUT_SECONDS = 1800
CHECK_GRACE_SECONDS = 900


def load_groups(path: Path = REGISTRY) -> dict[str, dict]:
    "``{group: {\"check\": slug, \"jobs\": {job slug: max age in hours}}}``, in file order."
    groups: dict[str, dict] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            entry = groups.setdefault(row["group"], {"check": row["check"], "jobs": {}})
            if entry["check"] != row["check"]:
                raise ValueError(f"group {row['group']} names two checks: {entry['check']}, {row['check']}")
            if row["slug"] in entry["jobs"]:
                raise ValueError(f"job {row['slug']} is listed twice in group {row['group']}")
            entry["jobs"][row["slug"]] = float(row["max_age_hours"])
    return groups


def running_since(now: dt.datetime, root: Path | str | None = None) -> dt.datetime:
    "When the rollup first ran: a job with no stamp is only a problem once this is older than its limit."
    path = job_stamp.stamp_dir(root) / SINCE_FILE
    found = job_stamp._read_time(path)
    if found:
        return found
    try:
        job_stamp._write(path, now.strftime(job_stamp.TIME_FORMAT) + "\n")
    except OSError:
        pass
    return now


def _hours(delta: dt.timedelta) -> str:
    return f"{delta.total_seconds() / 3600:.1f}h"


def job_problem(slug: str, limit_hours: float, now: dt.datetime, since: dt.datetime, root: Path | str | None = None) -> str:
    "\"\" when the job is fine, else one short reason naming it."
    stamp = job_stamp.read(slug, root=root)
    ok_at, fail_at = stamp["ok_at"], stamp["fail_at"]
    if fail_at and (not ok_at or fail_at > ok_at):
        why = f": {stamp['message']}" if stamp["message"] else ""
        return f"{slug} failed {_hours(now - fail_at)} ago{why}"
    if ok_at:
        age = now - ok_at
        return f"{slug} quiet for {_hours(age)} (limit {limit_hours:g}h)" if age > dt.timedelta(hours=limit_hours) else ""
    if now - since > dt.timedelta(hours=limit_hours):
        return f"{slug} has never reported (limit {limit_hours:g}h)"
    return ""


def evaluate(groups: dict[str, dict], now: dt.datetime, root: Path | str | None = None) -> dict[str, list[str]]:
    "``{group: [problem, ...]}``, an empty list for a healthy group."
    since = running_since(now, root)
    return {
        name: [p for slug, hours in entry["jobs"].items() if (p := job_problem(slug, hours, now, since, root))]
        for name, entry in groups.items()
    }


def message_for(name: str, entry: dict, problems: list[str]) -> str:
    if not problems:
        return f"{name}: all {len(entry['jobs'])} jobs reported in time"
    return (f"{name}: {len(problems)} of {len(entry['jobs'])} jobs need a look | " + "; ".join(problems))[:MESSAGE_LIMIT]


def run(base: str, *, dry_run: bool = False, now: dt.datetime | None = None, root: Path | str | None = None, path: Path = REGISTRY) -> int:
    "Ping each group's check. 0 when every ping was delivered (a red one is the alert, not a failure of this job)."
    now = now or dt.datetime.now(dt.timezone.utc)
    groups = load_groups(path)
    undelivered = 0
    for name, problems in evaluate(groups, now, root).items():
        text = message_for(name, groups[name], problems)
        if dry_run:
            print(f"{'FAIL' if problems else 'ok  '} {groups[name]['check']}: {text}")
        elif not host_heartbeat.send(base, groups[name]["check"], fail=bool(problems), message=text, tries=3):
            undelivered += 1
    return 1 if undelivered else 0


def status(now: dt.datetime | None = None, root: Path | str | None = None, path: Path = REGISTRY) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    groups = load_groups(path)
    since = running_since(now, root)
    for name, entry in groups.items():
        print(f"{name} ({entry['check']})")
        for slug, hours in entry["jobs"].items():
            problem = job_problem(slug, hours, now, since, root)
            stamp = job_stamp.read(slug, root=root)
            seen = stamp["ok_at"].strftime("%m-%d %H:%M") if stamp["ok_at"] else "never"
            print(f"  {'!!' if problem else 'ok'} {slug:<32} last ok {seen}  {problem}".rstrip())
    return 0


def check_bodies(path: Path = REGISTRY) -> list[dict]:
    return [
        {
            "name": f"jobs: {name}",
            "slug": entry["check"],
            "tags": "jobs",
            "timeout": CHECK_TIMEOUT_SECONDS,
            "grace": CHECK_GRACE_SECONDS,
            "desc": "One ping per run from job_rollup.py. Red means a job in this group failed, went quiet or never reported; "
            "the message names it. Jobs: " + ", ".join(entry["jobs"]) + ".",
        }
        for name, entry in load_groups(path).items()
    ]


def ensure_checks(key: str) -> int:
    for body in check_bodies():
        result = host_heartbeat._api_post({**body, "channels": "*", "unique": ["slug"]}, key)
        print(f"{result.get('slug')}: status={result.get('status')} timeout={result.get('timeout')}s grace={result.get('grace')}s")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("mode", choices=("status", "run", "ensure-checks"))
    parser.add_argument("--dry-run", action="store_true", help="run: print the decision, send nothing")
    args = parser.parse_args(argv)
    if args.mode == "status":
        return status()
    if args.mode == "ensure-checks":
        key = os.environ.get("HC_API_KEY", "").strip()
        if not key:
            print("ensure-checks needs HC_API_KEY in the environment", file=sys.stderr)
            return 2
        return ensure_checks(key)
    base = host_heartbeat.ping_base()
    if not base and not args.dry_run:
        print(f"{host_heartbeat.BASE_VAR} is not set and not in {host_heartbeat.ENV_FILE}", file=sys.stderr)
        return 2
    return run(base, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
