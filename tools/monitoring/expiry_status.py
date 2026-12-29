#!/usr/bin/env python3
"Expiry dates: served TLS certificates, certificate files on this box, Key Vault secrets."
from __future__ import annotations

import argparse
import datetime as dt
import json
import socket
import ssl
import subprocess
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from atomic_json import atomic_write_json

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = REPO_ROOT / "telemetry" / "expiry-status.json"
CERT_FILES = ["/opt/caseforge-documenso/ts-cert.pem"]
PERMISSION_ROWS = [("Azure app registration client secrets", "Application.Read.All")]
Runner = Callable[[list[str]], str]


def _run(argv: list[str]) -> str:
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=True)
    return done.stdout


def parse_enddate(text: str) -> str:
    "``notAfter=Nov 10 12:00:00 2026 GMT`` (openssl) as ISO UTC."
    value = text.strip().split("=", 1)[1]
    return dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(value), dt.timezone.utc).isoformat(timespec="seconds")


def parse_kv_list(text: str) -> list[dict]:
    "``az keyvault secret list`` JSON as {name, expires_at} (names and dates only)."
    out = []
    for item in json.loads(text):
        attrs = item.get("attributes") or {}
        out.append({"name": str(item.get("name") or ""), "expires_at": str(attrs.get("expires") or "")})
    return out


def served_expiry(host: str, timeout: float = 10.0) -> str:
    ctx = ssl.create_default_context()
    with socket.create_connection((host, 443), timeout=timeout) as sock, ctx.wrap_socket(sock, server_hostname=host) as tls:
        cert = tls.getpeercert()
    return dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), dt.timezone.utc).isoformat(timespec="seconds")


def _row(kind: str, name: str, **extra) -> dict:
    return {"kind": kind, "name": name, "expires_at": "", "state": "unknown", "note": "", **extra}


def collect(
    hostnames: list[str],
    vault: str,
    *,
    probe: Callable[[str], str] = served_expiry,
    runner: Runner = _run,
    cert_files: list[str] | None = None,
    now: dt.datetime | None = None,
) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    rows: list[dict] = []
    for host in hostnames:
        row = _row("served", host)
        try:
            row.update(expires_at=probe(host), state="ok")
        except Exception as exc:
            row["note"] = f"Could not check ({type(exc).__name__})"
        rows.append(row)
    for path in CERT_FILES if cert_files is None else cert_files:
        if not Path(path).exists():
            continue
        row = _row("file", Path(path).name)
        try:
            row.update(expires_at=parse_enddate(runner(["openssl", "x509", "-enddate", "-noout", "-in", path])), state="ok")
        except Exception as exc:
            row["note"] = f"Could not check ({type(exc).__name__})"
        rows.append(row)
    if vault:
        try:
            for secret in parse_kv_list(runner(["az", "keyvault", "secret", "list", "--vault-name", vault, "--output", "json"])):
                row = _row("secret", secret["name"], expires_at=secret["expires_at"])
                row["state"] = "ok" if secret["expires_at"] else "no_expiry"
                rows.append(row)
        except Exception as exc:
            row = _row("secret", "Key Vault secrets")
            row["note"] = f"Could not check ({type(exc).__name__})"
            rows.append(row)
    for name, permission in PERMISSION_ROWS:
        row = _row("permission", name)
        row.update(state="needs_permission", note=f"needs a permission: {permission}")
        rows.append(row)
    return {"generated_at": now.isoformat(timespec="seconds"), "rows": rows}


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    sys.path.insert(0, str(REPO_ROOT / "tools"))
    import firm_profile

    profile = firm_profile.load_profile()
    hosts = sorted({h for h in profile.hostnames.values() if "." in h and not h.endswith(".ts.net")})
    atomic_write_json(SNAPSHOT, collect(hosts, profile.key_vault_name))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
