#!/usr/bin/env python3
"deploy_status.py -- what the production box is running, how far behind main, and when it last deployed."
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

def _repo_name() -> str:
    "The checkout's name, taken from the git common dir so a linked worktree still gives the real one."
    r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True,
                       text=True, timeout=10, cwd=Path(__file__).resolve().parent)
    return Path(r.stdout.strip()).parent.name


REPO_DIR = "/root/" + _repo_name()

_REMOTE = r"""
cd {repo} || exit 2
eval "$(sed -n '/^_persistent_service_units()/,/^}/p' tools/run-*deploy.sh)"
src() { s="$(git log -1 --format=%B "$1" 2>/dev/null | sed -n 's/^Source: \([0-9a-f]\{40\}\)$/\1/p')"; echo "${s:-$1}"; }
echo "HEAD $(src "$(git rev-parse HEAD)") $(git log -1 --format=%ct)"
echo "PULL $(git reflog --date=unix --format='%gd %gs' -n 200 | command grep -m1 -E 'pull|merge' | sed -E 's/.*@\{([0-9]+)\}.*/\1/')"
m="$(ls "$(git rev-parse --absolute-git-dir)"/*deployed-sha 2>/dev/null | head -1)"
[ -n "$m" ] && echo "MARKER $(src "$(cat "$m")") $(stat -c %Y "$m")" || echo "MARKER none 0"
[ -f telemetry/deploy-status.json ] && echo "STAGE $(cat telemetry/deploy-status.json)"
[ -f telemetry/deploy.hold ] && echo "HOLD yes"
g="$(git rev-parse -q --verify refs/remotes/origin/deploy/green)" && echo "GREEN $(src "$g")" || echo "GREEN none"
for u in $(_persistent_service_units "$PWD"); do
  echo "UNIT $u $(date -d "$(systemctl show "$u" -p ActiveEnterTimestamp --value)" +%s 2>/dev/null || echo 0)"
done
"""


def ago(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 90:
        return f"{s}s ago"
    if s < 5400:
        return f"{s // 60} min ago"
    if s < 172800:
        return f"{s / 3600:.1f} h ago"
    return f"{s // 86400} days ago"


def parse(text: str) -> dict:
    out: dict = {"units": {}}
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "HEAD":
            out["head"], out["head_ct"] = parts[1], int(parts[2])
        elif parts[0] == "PULL":
            out["last_pull"] = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        elif parts[0] == "MARKER":
            out["marker"], out["marker_ts"] = parts[1], int(parts[2])
        elif parts[0] == "UNIT":
            out["units"][parts[1]] = int(parts[2])
        elif parts[0] == "STAGE":
            try:
                stage = json.loads(line[len("STAGE "):])
            except ValueError:
                stage = {}
            out["stage"] = stage if isinstance(stage, dict) else {}
        elif parts[0] == "HOLD":
            out["hold"] = True
        elif parts[0] == "GREEN":
            out["green"] = parts[1] if len(parts) > 1 else "none"
    return out


def summarise(d: dict, tip: str, behind: int, pending_deploy: int, now: float) -> list[str]:
    "Pure: turn the facts into report lines. `behind` counts main commits not yet pulled;"
    lines = []
    stage = d.get("stage") or {}
    if stage.get("stage"):
        detail = f" ({stage['detail']})" if stage.get("detail") and stage["stage"] not in ("done",) else ""
        lines.append(f"last run  {stage['stage']}{detail}  commit {str(stage.get('commit', ''))[:8]}  at {stage.get('at', '?')}")
    if d.get("hold"):
        lines.append("HOLD      telemetry/deploy.hold exists: nothing deploys by itself until it is removed")
    green = d.get("green", "none")
    if green not in ("none", "") and d.get("marker") not in ("none", None) and green != d["marker"]:
        lines.append(f"waiting   the green commit production last saw is {green[:8]}; it deploys within a minute unless held")
    pulled = d["head"] == tip
    lines.append(
        f"pulled    {d['head'][:8]}  commit {ago(now - d['head_ct'])}, last pull {ago(now - d['last_pull'])}  "
        + ("(= main)" if pulled else f"({behind} commits behind main)")
    )
    if d["marker"] == "none":
        lines.append("deployed  no marker (seeded, never deployed by the job)")
    else:
        lines.append(
            f"deployed  {d['marker'][:8]}  written {ago(now - d['marker_ts'])}  "
            + ("(= pulled)" if d["marker"] == d["head"] else f"({pending_deploy} pulled commits not deployed)")
        )
    for unit, started in sorted(d["units"].items()):
        stale = d["marker"] not in ("none", d["head"]) and started < d["last_pull"]
        lines.append(f"  {unit:28} started {ago(now - started):>12}" + ("   OLDER THAN LAST PULL" if stale else ""))
    return lines


def _count(repo_args: list[str]) -> int:
    r = subprocess.run(["git", *repo_args], capture_output=True, text=True, timeout=30)
    return int(r.stdout.strip() or 0) if r.returncode == 0 else -1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default=os.environ.get("DEPLOY_STATUS_HOST", "") or "caseforge-production", help="ssh host of the production box")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not args.host:
        ap.error("--host or DEPLOY_STATUS_HOST is required")
    subprocess.run(["git", "fetch", "-q", "origin", "main"], timeout=120)
    tip = subprocess.run(["git", "rev-parse", "origin/main"], capture_output=True, text=True, timeout=10).stdout.strip()
    r = subprocess.run(
        ["ssh", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes", args.host, _REMOTE.replace("{repo}", REPO_DIR)],
        capture_output=True, text=True, timeout=60,
    )
    if r.returncode != 0:
        print(f"unreachable or failed: {args.host} (exit {r.returncode})", file=sys.stderr)
        return 2
    d = parse(r.stdout)
    behind = _count(["rev-list", "--count", f"{d['head']}..{tip}"])
    pending = _count(["rev-list", "--count", f"{d['marker']}..{d['head']}"]) if d["marker"] != "none" else -1
    if args.json:
        print(json.dumps({**d, "tip": tip, "behind_main": behind, "pulled_not_deployed": pending}))
    else:
        print("\n".join(summarise(d, tip, behind, pending, time.time())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
