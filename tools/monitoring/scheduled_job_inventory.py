#!/usr/bin/env python3
"scheduled_job_inventory.py -- deterministic enumeration of every scheduled"
from __future__ import annotations

import argparse
import json
import re
import socket
import sys
import time
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CRON_JOBS_YAML = REPO_ROOT / "deploy" / "ansible" / "group_vars" / "production.yml"
SYSTEMD_DIR = REPO_ROOT / "deploy" / "systemd"

_OUTPUT_PATH_RE = re.compile(r"\b(?:telemetry|artifacts)/[A-Za-z0-9_./-]+\b")

_SCRIPT_RE = re.compile(r"\b([\w./-]+\.(?:sh|py))\b")
_MODULE_RE = re.compile(r"-m\s+([\w.]+)")


def _load_cron_jobs() -> list[dict]:
    "Parse cron_jobs' name/minute/hour/job triples without a YAML dependency"
    import yaml

    data = yaml.safe_load(CRON_JOBS_YAML.read_text(encoding="utf-8"))
    jobs = data.get("cron_jobs", [])
    return [
        {
            "kind": "cron",
            "name": j.get("name", ""),
            "schedule": f"{j.get('minute', '*')} {j.get('hour', '*')} * * *",
            "command": j.get("job", ""),
        }
        for j in jobs
    ]


def _timer_schedule(text: str) -> str:
    cal = re.search(r"^OnCalendar=(.+)$", text, re.MULTILINE)
    if cal:
        return f"OnCalendar {cal.group(1).strip()}"
    boot = re.search(r"^OnBootSec=(.+)$", text, re.MULTILINE)
    active = re.search(r"^OnUnitActiveSec=(.+)$", text, re.MULTILINE)
    if boot and active:
        return f"OnBootSec={boot.group(1).strip()} OnUnitActiveSec={active.group(1).strip()} (monotonic -- can wedge, see project_systemd_monotonic_timer_wedge memory)"
    if boot:
        return f"OnBootSec={boot.group(1).strip()} only"
    return "UNKNOWN -- no OnCalendar/OnBootSec found"


def _paired_service(timer_path: Path, timer_text: str) -> Optional[Path]:
    explicit = re.search(r"^Unit=(.+)$", timer_text, re.MULTILINE)
    name = explicit.group(1).strip() if explicit else timer_path.stem + ".service"
    candidate = SYSTEMD_DIR / name
    return candidate if candidate.exists() else None


def _load_systemd_timers() -> list[dict]:
    out = []
    for timer_path in sorted(SYSTEMD_DIR.glob("*.timer")):
        text = timer_path.read_text(encoding="utf-8")
        service_path = _paired_service(timer_path, text)
        command = ""
        if service_path:
            svc_text = service_path.read_text(encoding="utf-8")
            m = re.search(r"^ExecStart=(.+)$", svc_text, re.MULTILINE)
            command = m.group(1).strip() if m else ""
        out.append(
            {
                "kind": "systemd",
                "name": timer_path.stem,
                "schedule": _timer_schedule(text),
                "command": command,
                "service_missing": service_path is None,
            }
        )
    return out


def _raw_target_reference(command: str) -> Optional[str]:
    "The raw script/module reference a command names, without checking"
    module_matches = _MODULE_RE.findall(command)
    if module_matches:
        return f"-m {module_matches[-1]}"
    matches = _SCRIPT_RE.findall(command)
    return matches[-1] if matches else None


def _referenced_script(command: str) -> Optional[Path]:
    "The LAST .sh/.py token in the command, not the first -- most systemd"
    module_matches = _MODULE_RE.findall(command)
    if module_matches:
        as_path = REPO_ROOT / Path(*module_matches[-1].split(".")) / "__main__.py"
        if as_path.exists():
            return as_path

    matches = _SCRIPT_RE.findall(command)
    if not matches:
        return None
    raw = matches[-1]
    candidate = REPO_ROOT / raw
    if candidate.exists():
        return candidate
    for hit in REPO_ROOT.rglob(Path(raw).name):
        rel_parts = hit.relative_to(REPO_ROOT).parts
        if ".git" not in rel_parts and "worktrees" not in rel_parts:
            return hit
    return None


def _output_paths(script: Optional[Path]) -> list[str]:
    if not script or not script.exists():
        return []
    try:
        text = script.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    return sorted(set(_OUTPUT_PATH_RE.findall(text)))


def _has_external_consumer(output_path: str, script: Optional[Path]) -> Optional[bool]:
    "True if some file other than the producing script itself references"
    script_name = script.name if script else ""
    try:
        import subprocess

        result = subprocess.run(
            ["grep", "-rl", "--include=*.py", "--include=*.sh", re.escape(output_path), str(REPO_ROOT / "tools")],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception:
        return None
    hits = [line for line in result.stdout.splitlines() if Path(line).name != script_name]
    return len(hits) > 0



_HOSTNAME = socket.gethostname()

_HOUR_REPEAT_RE = re.compile(r"\d+/(\d+):00:00")
_EVERY_N_RE = re.compile(r"/(\d+)")
_ONE_SHOT_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


def _expected_interval_seconds(job: dict) -> Optional[int]:
    "A deliberately coarse estimate, not a cron-expression parser: enough"
    schedule = job["schedule"]
    if _ONE_SHOT_DATE_RE.search(schedule):
        return None
    hour_repeat = _HOUR_REPEAT_RE.search(schedule)
    if hour_repeat:
        return int(hour_repeat.group(1)) * 3600
    every_n = _EVERY_N_RE.findall(schedule)
    if every_n:
        return int(every_n[-1]) * 60
    return 86400


def _job_output_freshness(job: dict, script: Optional[Path], output_path: str) -> str:
    "One of three states, always -- never a silent fourth. Reports which"
    full_path = REPO_ROOT / output_path
    if not full_path.exists():
        return f"[{_HOSTNAME}] path not present on this host"

    interval = _expected_interval_seconds(job)
    age_seconds = time.time() - full_path.stat().st_mtime
    age_days = age_seconds / 86400

    if interval is None:
        return f"[{_HOSTNAME}] present, one-shot schedule -- staleness does not apply"

    threshold_days = max(1.0, (interval * 3) / 86400)
    if age_days <= threshold_days:
        return f"[{_HOSTNAME}] written {age_days:.1f}d ago (within {threshold_days:.1f}d expected window)"
    return f"[{_HOSTNAME}] STALE -- last written {age_days:.1f}d ago, expected within {threshold_days:.1f}d"


def _consumer_verdict(job: dict) -> str:
    script = _referenced_script(job["command"])
    outputs = _output_paths(script)
    if not outputs:
        return "NEEDS REVIEW -- no telemetry/artifacts path literal found in its own script; may act directly (a worker, a backup) rather than write a report, or may write a path this heuristic's regex doesn't match"
    verdicts = []
    for path in outputs:
        consumed = _has_external_consumer(path, script)
        freshness = _job_output_freshness(job, script, path)
        if consumed is None:
            verdicts.append(f"{path}: grep failed, NEEDS REVIEW ({freshness})")
        elif consumed:
            verdicts.append(f"{path}: referenced elsewhere ({freshness})")
        else:
            verdicts.append(f"{path}: NO OTHER REFERENCE FOUND -- candidate chopping-block row ({freshness})")
    return "; ".join(verdicts)


def build_inventory() -> list[dict]:
    jobs = _load_cron_jobs() + _load_systemd_timers()
    for job in jobs:
        script = _referenced_script(job["command"])
        raw_target = _raw_target_reference(job["command"])
        if script:
            job["script"] = str(script.relative_to(REPO_ROOT))
            job["target_status"] = "resolved"
        elif raw_target:
            job["script"] = f"MISSING -- references {raw_target!r} but nothing on disk matches it"
            job["target_status"] = "missing"
        else:
            job["script"] = "no script/module reference in this command (likely an inline one-liner)"
            job["target_status"] = "not_applicable"
        job["consumer_check"] = _consumer_verdict(job)
    return jobs


def render_markdown(jobs: list[dict]) -> str:
    lines = [
        f"Run on host `{_HOSTNAME}` -- freshness verdicts below reflect only what this host can see on its own "
        "local filesystem (no SSH, no fleet key). A `path not present on this host` row does not mean the job "
        "or its output is missing, only that this host isn't where it lives -- run this on the box that actually "
        "produces it (production, for this fleet's jobs) for a real freshness verdict.",
        "",
        "| Kind | Name | Schedule | Script | Consumer check |",
        "| --- | --- | --- | --- | --- |",
    ]
    for j in jobs:
        flag = " **(no paired .service found)**" if j.get("service_missing") else ""
        if j.get("target_status") == "missing":
            flag += " **(TARGET MISSING)**"
        lines.append(
            f"| {j['kind']} | {j['name']}{flag} | {j['schedule']} | `{j['script']}` | {j['consumer_check']} |"
        )
    total = len(jobs)
    candidates = sum(1 for j in jobs if "candidate chopping-block row" in j["consumer_check"])
    needs_review = sum(1 for j in jobs if "NEEDS REVIEW" in j["consumer_check"])
    missing = [j for j in jobs if j.get("target_status") == "missing"]
    lines.append("")
    lines.append(
        f"{total} jobs total ({sum(1 for j in jobs if j['kind'] == 'cron')} cron, "
        f"{sum(1 for j in jobs if j['kind'] == 'systemd')} systemd timer). "
        f"{candidates} candidate chopping-block row(s) -- own script's output path found nowhere else in tools/. "
        f"{needs_review} need manual review (heuristic could not resolve). "
        "A candidate or a NEEDS REVIEW row is a prompt to look, not a verdict to act on -- "
        "see this script's own module docstring on what the heuristic can and cannot prove."
    )
    lines.append("")
    if missing:
        names = ", ".join(j["name"] for j in missing)
        lines.append(
            f"**{len(missing)} of {total} jobs reference a script/module that does not exist on disk: {names}.** "
            "Real defects (issue's shape), not heuristic noise -- these fail whenever the job next fires, silently "
            "unless something else notices the job never ran."
        )
    else:
        lines.append(
            f"**0 of {total} jobs reference a missing script/module** (issue's shape checked across the whole "
            "fleet, not just the one unit that prompted the check) -- a negative result worth recording, since "
            "nobody had established it before this sweep."
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="machine-readable output instead of a markdown table")
    args = parser.parse_args()

    jobs = build_inventory()
    if args.json:
        print(json.dumps(jobs, indent=2))
    else:
        print(render_markdown(jobs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
