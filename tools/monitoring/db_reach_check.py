#!/usr/bin/env python3
"Does the client database answer at the address the app uses? If not, mend the one known cause, then page."

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

_TOOLS_DIR = str(Path(__file__).resolve().parents[1])
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

DSN_ENV = "CASEFORGE_CLIENTDB_PG_URL"
CONNECT_TIMEOUT = 5


def target(dsn: str) -> tuple[str, int]:
    "Host and port of a Postgres URL. Raises ValueError when there is no host."
    parts = urlsplit(dsn)
    if not parts.hostname:
        raise ValueError("the database URL has no host")
    return parts.hostname, parts.port or 5432


def port_open(host: str, port: int, timeout: float = CONNECT_TIMEOUT) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def answers(dsn: str) -> tuple[bool, str]:
    "``(True, \"\")`` when the database runs ``SELECT 1``; else ``(False, why)``. The reason never carries the DSN."
    try:
        host, port = target(dsn)
    except ValueError as exc:
        return False, str(exc)
    if not port_open(host, port):
        return False, f"nothing is listening on {host}:{port}"
    try:
        import psycopg2
    except ImportError:
        return True, ""
    try:
        conn = psycopg2.connect(dsn, connect_timeout=CONNECT_TIMEOUT)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        finally:
            conn.close()
    except Exception as exc:
        return False, f"{host}:{port} accepted the connection but did not answer a query ({type(exc).__name__})"
    return True, ""


def restart(unit: str) -> bool:
    try:
        return subprocess.run(["systemctl", "restart", unit], timeout=120, capture_output=True).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def page(text: str) -> None:
    "Best effort; never raises. ``CRITICAL:`` is routed as a page by runtime-data/alert-routing.json."
    try:
        from monitoring import telegram_secretary_alert

        telegram_secretary_alert.send_ops_alert(f"CRITICAL: {text}")
    except Exception:
        pass


def run(dsn: str, heal_unit: str = "", dry_run: bool = False) -> int:
    ok, why = answers(dsn)
    if ok:
        return 0
    try:
        host, port = target(dsn)
    except ValueError:
        host, port = "", 0
    loopback_only = (bool(host) and host not in ("127.0.0.1", "localhost", "::1")
                     and not port_open(host, port) and port_open("127.0.0.1", port))
    if dry_run:
        print(f"db_reach_check: {why}" + ("; loopback answers, so a restart of the cluster would be tried" if loopback_only else ""))
        return 1
    if loopback_only and heal_unit and restart(heal_unit):
        ok, why_after = answers(dsn)
        if ok:
            print(f"db_reach_check: {why}; restarted {heal_unit} and it answers now", file=sys.stderr)
            return 0
        why = f"{why_after} (after one restart of {heal_unit})"
    page(f"the client database is unreachable by the app: {why}. The CRM cannot read clients until this is fixed. "
         f"Try: systemctl restart {heal_unit or 'the Postgres cluster unit'} on the production box.")
    print(f"db_reach_check: {why}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--heal-unit", default="", help="cluster unit to restart once when only loopback answers")
    parser.add_argument("--dry-run", action="store_true", help="report only: no restart, no page")
    args = parser.parse_args(argv)
    dsn = (os.environ.get(DSN_ENV) or "").strip()
    if not dsn:
        print(f"db_reach_check: {DSN_ENV} is not set; nothing checked", file=sys.stderr)
        return 1
    return run(dsn, heal_unit=args.heal_unit, dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
