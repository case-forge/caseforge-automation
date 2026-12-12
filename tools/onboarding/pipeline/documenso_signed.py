from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from typing import Any, Callable

log = logging.getLogger(__name__)

KINDS = ("loa", "ws", "laa")
CONTAINER_ENV = "DOCUMENSO_DB_CONTAINER"
DEFAULT_CONTAINER = "documenso-postgres-1"
OFF_ENV = "DOCUMENSO_DB_SCAN"
CACHE_SECONDS = 60
TIMEOUT_SECONDS = 20

QUERY = r"""
SELECT e."externalId",
       CASE
         WHEN e.title ~* '^(new client form & )?letter of authority' THEN 'loa'
         WHEN e.title ~* '^witness statement' THEN 'ws'
         WHEN e.title ~* '^legal aid declaration' THEN 'laa'
       END AS kind,
       to_char(min(e."completedAt") AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
FROM "Envelope" e
WHERE e."deletedAt" IS NULL AND e.type = 'DOCUMENT' AND e.status = 'COMPLETED' AND e."completedAt" IS NOT NULL
  AND e."externalId" ~ '^[0-9]+$'
GROUP BY 1, 2
HAVING CASE
         WHEN e.title ~* '^(new client form & )?letter of authority' THEN 'loa'
         WHEN e.title ~* '^witness statement' THEN 'ws'
         WHEN e.title ~* '^legal aid declaration' THEN 'laa'
       END IS NOT NULL
"""

_cache: dict[str, Any] = {"at": 0.0, "value": {}}


def _run(sql: str) -> str:
    container = os.environ.get(CONTAINER_ENV, DEFAULT_CONTAINER)
    cmd = [
        "docker", "exec", "-i", "-e", "PGOPTIONS=-c default_transaction_read_only=on", container,
        "psql", "-U", "documenso", "-d", "documenso", "-At", "-F", "|", "-v", "ON_ERROR_STOP=1", "-f", "-",
    ]
    done = subprocess.run(cmd, input=sql, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False)
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip()[:200] or f"exit {done.returncode}")
    return done.stdout


def parse(text: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for line in text.splitlines():
        parts = line.strip().split("|")
        if len(parts) != 3:
            continue
        matter, kind, when = (p.strip() for p in parts)
        if matter.isdigit() and kind in KINDS and when:
            out.setdefault(matter, {})[kind] = when
    return out


def signed_by_matter(*, runner: Callable[[str], str] | None = None, use_cache: bool = True) -> dict[str, dict[str, str]]:
    if os.environ.get(OFF_ENV, "1") == "0":
        return {}
    now = time.monotonic()
    if runner is None and use_cache and _cache["value"] and now - _cache["at"] < CACHE_SECONDS:
        return _cache["value"]
    try:
        value = parse((runner or _run)(QUERY))
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        log.warning("documenso signed dates unavailable: %s", exc)
        return {}
    if runner is None:
        _cache.update(at=now, value=value)
    return value


def completed_at_for_document(document_id: str, *, runner: Callable[[str], str] | None = None) -> str:
    number = str(document_id or "").strip()
    if not number.isdigit() or os.environ.get(OFF_ENV, "1") == "0":
        return ""
    sql = (
        "SELECT to_char(e.\"completedAt\" AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') FROM \"Envelope\" e "
        f"WHERE e.\"secondaryId\" = 'document_{number}' AND e.type = 'DOCUMENT' AND e.status = 'COMPLETED' "
        "AND e.\"deletedAt\" IS NULL AND e.\"completedAt\" IS NOT NULL"
    )
    try:
        out = (runner or _run)(sql)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        log.warning("documenso completion time unavailable for a document: %s", exc)
        return ""
    when = out.strip().splitlines()[0].strip() if out.strip() else ""
    return when if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", when) else ""
