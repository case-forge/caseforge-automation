#!/usr/bin/env python3
"healthchecks_schedules.py -- make each cron job's Healthchecks check follow its own schedule."
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PRODUCTION_VARS = REPO_ROOT / "deploy" / "ansible" / "group_vars" / "production.yml"
TZ = "Europe/London"
CONTAINER = "caseforge-healthchecks"

GRACE_OVERRIDES = {"rag-extract": 86400}

_SHOW_CHECKS = (
    "import json;from hc.api.models import Check;"
    "print('@@'+json.dumps([dict(slug=c.slug,uuid=str(c.code),kind=c.kind,timeout=int(c.timeout.total_seconds()),"
    "grace=int(c.grace.total_seconds()),schedule=c.schedule,tz=c.tz,status=c.status) for c in Check.objects.all()]))"
)


def _script_of(job: str) -> Path | None:
    match = re.search(r"(tools/[\w./-]+\.sh)", job)
    return REPO_ROOT / match.group(1) if match else None


def _slug_of(script: Path | None) -> str | None:
    if not script or not script.is_file():
        return None
    match = re.search(r"^\s*caseforge_job_init\s+([a-z0-9-]+)", script.read_text(encoding="utf-8"), re.M)
    return match.group(1) if match else None


def _grace_seconds(minute: str) -> int:
    "Long enough that a slow run is not a false alarm, short enough to matter. A job"
    match = re.fullmatch(r"(?:\*|\d+-\d+)/(\d+)", minute)
    if match:
        return max(600, 2 * int(match.group(1)) * 60)
    return 3600


def desired_checks() -> tuple[dict[str, dict], dict[str, list[str]]]:
    "({slug: {schedule, tz, grace}}, {slug: [cron job names]} for slugs that need a person)."
    production = yaml.safe_load(PRODUCTION_VARS.read_text(encoding="utf-8")) or {}
    by_slug: dict[str, list[dict]] = {}
    for job in production.get("cron_jobs") or []:
        if "special_time" in job:
            continue
        slug = _slug_of(_script_of(job.get("job", "")))
        if slug:
            by_slug.setdefault(slug, []).append(job)
    desired: dict[str, dict] = {}
    manual: dict[str, list[str]] = {}
    for slug, jobs in sorted(by_slug.items()):
        if len(jobs) > 1:
            manual[slug] = [j["name"] for j in jobs]
            continue
        job = jobs[0]
        minute = str(job.get("minute", "*"))
        desired[slug] = {
            "schedule": f"{minute} {job.get('hour', '*')} * * {job.get('weekday', '*')}",
            "tz": TZ,
            "grace": GRACE_OVERRIDES.get(slug, _grace_seconds(minute)),
        }
    return desired, manual


def live_checks_from_docker() -> list[dict]:
    result = subprocess.run(
        ["docker", "exec", CONTAINER, "python", "/opt/healthchecks/manage.py", "shell", "-c", _SHOW_CHECKS],
        capture_output=True, text=True, timeout=60, check=False,
    )
    for line in result.stdout.splitlines():
        if line.startswith("@@"):
            return json.loads(line[2:])
    raise RuntimeError(f"could not read checks from {CONTAINER}: {result.stderr.strip()[:200] or 'no output'}")


def diff(desired: dict[str, dict], live: list[dict]) -> list[dict]:
    "One action per desired check: create, update, or nothing (omitted)."
    by_slug = {c["slug"]: c for c in live}
    actions = []
    for slug, want in desired.items():
        have = by_slug.get(slug)
        if have is None:
            actions.append({"action": "create", "slug": slug, **want})
        elif (have["kind"], have.get("schedule"), have.get("tz"), have["grace"]) != ("cron", want["schedule"], want["tz"], want["grace"]):
            actions.append({"action": "update", "slug": slug, "uuid": have["uuid"], "was": _describe(have), **want})
    return actions


def _describe(check: dict) -> str:
    if check["kind"] == "cron":
        return f"cron {check.get('schedule')} {check.get('tz')} grace {check['grace']}s"
    return f"every {check['timeout']}s, grace {check['grace']}s"


def _api(method: str, path: str, body: dict | None = None) -> dict:
    base = os.environ.get("HC_API_URL", "http://127.0.0.1:8000").rstrip("/")
    request = urllib.request.Request(
        f"{base}/api/v3{path}", method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Api-Key": os.environ["HC_API_KEY"], "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read() or b"{}")


def apply(actions: list[dict]) -> None:
    for action in actions:
        payload = {"schedule": action["schedule"], "tz": action["tz"], "grace": action["grace"]}
        if action["action"] == "update":
            _api("POST", f"/checks/{action['uuid']}", payload)
        else:
            _api("POST", "/checks/", {"name": action["slug"], "slug": action["slug"], "unique": ["slug"], **payload})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live-json", help="read live checks from this file instead of the container")
    parser.add_argument("--apply", action="store_true", help="create and update checks through the API (needs HC_API_KEY)")
    args = parser.parse_args(argv)

    desired, manual = desired_checks()
    live = json.loads(Path(args.live_json).read_text()) if args.live_json else live_checks_from_docker()
    actions = diff(desired, live)
    in_sync = len(desired) - len(actions)
    for action in actions:
        was = f"  (was {action['was']})" if action["action"] == "update" else ""
        print(f"{action['action']:<7} {action['slug']:<26} cron {action['schedule']:<22} {action['tz']} grace {action['grace']}s{was}")
    for slug, names in manual.items():
        print(f"manual  {slug:<26} more than one cron entry: {', '.join(names)}")
    print(f"{len(actions)} to change, {in_sync} already in sync, {len(manual)} manual")
    if args.apply:
        if not os.environ.get("HC_API_KEY"):
            print("--apply needs HC_API_KEY in the environment", file=sys.stderr)
            return 2
        apply(actions)
        print("applied")
    return 0


if __name__ == "__main__":
    sys.exit(main())
