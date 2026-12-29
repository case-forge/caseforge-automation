#!/usr/bin/env python3
"Keep the status board's two sign-in lists the same (context/export-sites.md)."
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import urllib.request

API = "https://api.cloudflare.com/client/v4"
ENV_FILE = "/etc/export-board.env"
KEY = "EXPORT_BOARD_ALLOWED_EMAILS"
UNIT = "caseforge-export-board.service"


class SyncError(RuntimeError):
    pass


def plan(policy: set[str], board: set[str], remove: set[str]) -> tuple[set[str], dict[str, list[str]]]:
    "The list both sides should hold, and the changes to get there."
    wanted = (policy | board) - remove
    if not wanted:
        raise SyncError("that would leave nobody on the board's lists")
    changes = {
        "add to Access policy": sorted(wanted - policy),
        "add to board file": sorted(wanted - board),
        "remove from Access policy": sorted(policy & remove),
        "remove from board file": sorted(board & remove),
    }
    return wanted, {k: v for k, v in changes.items() if v}


def file_emails(text: str) -> set[str]:
    for line in text.splitlines():
        if line.startswith(KEY + "="):
            return {e.strip().lower() for e in line.split("=", 1)[1].split(",") if e.strip()}
    raise SyncError(f"{ENV_FILE} has no {KEY} line")


def new_file(text: str, emails: set[str]) -> str:
    return "".join(f"{KEY}={','.join(sorted(emails))}\n" if line.startswith(KEY + "=") else line for line in text.splitlines(keepends=True))


def policy_emails(policy: dict) -> set[str]:
    "Only a plain allow-list of addresses can be compared; anything wider (a domain, a group) needs a person."
    rules = policy.get("include") or []
    if policy.get("decision") != "allow" or policy.get("exclude") or policy.get("require") or any(set(r) != {"email"} for r in rules):
        raise SyncError("the Access policy is no longer a plain list of addresses: compare it by hand")
    return {r["email"]["email"].strip().lower() for r in rules}


def _api(path: str, body: dict | None = None):
    try:
        headers = {"X-Auth-Email": os.environ["CLOUDFLARE_API_EMAIL"], "X-Auth-Key": os.environ["CLOUDFLARE_GLOBAL_API_KEY"]}
    except KeyError as exc:
        raise SyncError(f"{exc.args[0]} is not set: run through tools/load_kv_secrets.py exec") from None
    request = urllib.request.Request(API + path, headers={**headers, "Content-Type": "application/json"},
                                     data=None if body is None else json.dumps(body).encode(), method="GET" if body is None else "PUT")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["result"]


def find_policy(host_prefix: str) -> tuple[str, dict]:
    found = []
    for account in _api("/accounts"):
        base = f"/accounts/{account['id']}/access/apps"
        for app in _api(base + "?per_page=100"):
            if app.get("domain", "").startswith(host_prefix):
                found += [(f"{base}/{app['id']}/policies/{p['id']}", p) for p in app.get("policies", [])]
    if len(found) != 1 or found[0][1].get("reusable"):
        raise SyncError(f"expected one non-reusable policy for {host_prefix}*, found {len(found)}")
    return found[0]


def _ssh(host: str, command: str, stdin: str | None = None) -> str:
    done = subprocess.run(["ssh", host, command], input=stdin, capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise SyncError(f"{host}: {done.stderr.strip()[-300:]}")
    return done.stdout


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="write the changes (default: report only)")
    ap.add_argument("--remove", action="append", default=[], metavar="EMAIL", help="take this address off both lists")
    ap.add_argument("--host", default="caseforge-production")
    ap.add_argument("--site", default="status.", help="the Access application's hostname starts with this")
    args = ap.parse_args(argv)
    try:
        path, policy = find_policy(args.site)
        text = _ssh(args.host, f"cat {shlex.quote(ENV_FILE)}")
        wanted, changes = plan(policy_emails(policy), file_emails(text), {e.strip().lower() for e in args.remove})
        if not changes:
            print(f"The two lists match ({len(wanted)} addresses).")
            return 0
        for what, who in changes.items():
            print(f"{what}: {', '.join(who)}")
        if not args.apply:
            print("Nothing written. Run again with --apply.")
            return 1
        if any("Access policy" in k for k in changes):
            body = {k: policy[k] for k in ("name", "decision", "exclude", "require", "precedence", "session_duration") if k in policy}
            _api(path, {**body, "include": [{"email": {"email": e}} for e in sorted(wanted)]})
        if any("board file" in k for k in changes):
            _ssh(args.host, f"cat > {shlex.quote(ENV_FILE)} && systemctl restart {UNIT} && systemctl is-active {UNIT}", new_file(text, wanted))
        after = policy_emails(find_policy(args.site)[1])
        if after != wanted or file_emails(_ssh(args.host, f"cat {shlex.quote(ENV_FILE)}")) != wanted:
            raise SyncError("written, but reading back does not match: check both lists now")
        print(f"Done. Both lists hold {len(wanted)} addresses.")
        return 0
    except SyncError as exc:
        print(f"export_board_signins: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
