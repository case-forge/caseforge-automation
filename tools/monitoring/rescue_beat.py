#!/usr/bin/env python3
"rescue_beat.py -- tell the rescue page what is working on this server, and carry out a restart it asks for."
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

EMAIL_UNITS = ("idemili-mail-intake-classifier", "idemili-mail-intake-azure-queue")
CRM_UNITS = ("ndichie-hub-api", "caseforge-client-viewer")
BOARD_UNIT = "caseforge-export-board"
SIGNING_CONTAINERS = ("documenso-seaweedfs-1", "documenso-documenso-1")

ACTIONS: dict[str, list[str]] = {
    "restart-crm": ["systemctl", "restart", *CRM_UNITS],
    "restart-connection": ["systemctl", "restart", "cloudflared"],
    "restart-signing": ["docker", "restart", *SIGNING_CONTAINERS],
    "restart-email": ["systemctl", "restart", *EMAIL_UNITS],
    "restart-board": ["systemctl", "restart", BOARD_UNIT],
    "restart-server": ["systemctl", "reboot"],
}
DIAGNOSE = "diagnose"
DIAGNOSE_REQUEST = Path("/run/caseforge-troubleshoot.json")
CHECK_SECONDS = 6
ACTION_SECONDS = 180


def _run(argv: list[str], timeout: int) -> bool:
    try:
        return subprocess.run(argv, capture_output=True, timeout=timeout, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _active(*units: str) -> bool:
    return all(_run(["systemctl", "is-active", "--quiet", u], CHECK_SECONDS) for u in units)


def _status(url: str) -> int:
    "The HTTP status at ``url``, 0 when nothing answered. A redirect or a refusal is still an answer."
    try:
        with urllib.request.urlopen(url, timeout=CHECK_SECONDS) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:
        return 0


def _answers(url: str) -> bool:
    return bool(url) and 0 < _status(url) < 500


def checks(env: dict[str, str]) -> dict[str, dict[str, bool]]:
    "``{service: {\"ok\": bool}}`` for every service the page lists."
    found = {
        "crm": _active(*CRM_UNITS) and _answers(env.get("RESCUE_CRM_URL", "")),
        "database": _run(["pg_isready", "-q", "-t", str(CHECK_SECONDS)], CHECK_SECONDS + 2),
        "connection": _status("http://127.0.0.1:20242/ready") == 200,
        "signing": _status("http://127.0.0.1:3000/api/health") == 200,
        "email": _active(*EMAIL_UNITS),
        "board": _answers("http://127.0.0.1:8741/"),
        "keys": _answers(env.get("RESCUE_VAULT_URL", "")),
    }
    return {name: {"ok": bool(ok)} for name, ok in found.items()}


def build_request(url: str, key: bytes, payload: dict, now: float | None = None) -> urllib.request.Request:
    "The signed POST: hex HMAC-SHA256 over ``timestamp.body``, as the page checks it."
    body = json.dumps(payload, separators=(",", ":")).encode()
    stamp = str(int(time.time() if now is None else now))
    return urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": "CaseForge-rescue/1.0", "X-Rescue-Timestamp": stamp,
        "X-Rescue-Signature": hmac.new(key, stamp.encode() + b"." + body, hashlib.sha256).hexdigest()})


def send(url: str, key: bytes, payload: dict) -> dict:
    with urllib.request.urlopen(build_request(url, key, payload), timeout=15) as resp:
        return json.loads(resp.read())


def start_troubleshooter(command: dict, report) -> int:
    "Leave the request where the troubleshooter reads it and start it without waiting, so these reports carry on."
    print("rescue_beat: troubleshooter")
    DIAGNOSE_REQUEST.unlink(missing_ok=True)
    with open(os.open(DIAGNOSE_REQUEST, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
        out.write(json.dumps({"id": command["id"], "note": str(command.get("note") or "")[:500]}))
    if _run(["systemctl", "start", "--no-block", "ikoro-troubleshooter.service"], CHECK_SECONDS):
        return 0
    report({"id": command["id"], "ok": False})
    return 1


def carry_out(command: dict, report) -> int:
    "Run one request and report how it went. A server restart is reported first: afterwards nobody is left to."
    action, ident = command.get("action"), command.get("id")
    if action == DIAGNOSE and re.fullmatch(r"[0-9a-f-]{36}", str(ident)):
        return start_troubleshooter(command, report)
    argv = ACTIONS.get(action) if isinstance(action, str) else None
    if argv is None:
        report({"id": ident, "ok": False})
        print("rescue_beat: refused a request that is not on the list", file=sys.stderr)
        return 1
    print(f"rescue_beat: {action}")
    if action == "restart-server":
        try:
            report({"id": ident, "ok": True})
        finally:
            ok = _run(argv, ACTION_SECONDS)
        return 0 if ok else 1
    ok = _run(argv, ACTION_SECONDS)
    report({"id": ident, "ok": ok})
    return 0 if ok else 1


def main(argv: list[str] | None = None, environ: dict[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="print the report; send nothing and restart nothing")
    args = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    if args.dry_run:
        print(json.dumps(checks(env)))
        return 0
    url, key = env.get("RESCUE_URL", ""), env.get("RESCUE_KEY", "").encode()
    if not (url and key):
        print("rescue_beat: RESCUE_URL and RESCUE_KEY must both be set", file=sys.stderr)
        return 2
    try:
        command = send(url, key, {"services": checks(env), "ready": True}).get("command")
        if not command:
            return 0
        return carry_out(command, lambda done: send(url, key, {"done": done, "ready": False}))
    except Exception as exc:
        print(f"rescue_beat: could not reach the page ({type(exc).__name__})", file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())
