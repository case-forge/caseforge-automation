
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SUPPRESSION_PATH = REPO_ROOT / "telemetry" / "mail-intake" / "secretary-suppressed-senders.json"

_DOMAIN_RE = re.compile(r"@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")


def sender_domain(sender_text: str) -> str:
    match = _DOMAIN_RE.search(str(sender_text or ""))
    return match.group(1).lower() if match else ""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def load_suppressed_domains() -> dict[str, dict[str, Any]]:
    if not SUPPRESSION_PATH.exists():
        return {}
    try:
        data = json.loads(SUPPRESSION_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    domains = data.get("domains")
    return domains if isinstance(domains, dict) else {}


def is_protected_domain(domain: str) -> bool:
    domain = str(domain or "").strip().lower().lstrip("@")
    if not domain:
        return False
    from email_sorter_common import CHAMBERS_DOMAINS, COURT_DOMAINS, FREEMAIL_DOMAINS

    if domain in FREEMAIL_DOMAINS:
        return True
    return any(
        domain == d or domain.endswith("." + d)
        for d in (str(x).lower().lstrip("@") for x in (*COURT_DOMAINS, *CHAMBERS_DOMAINS))
        if d
    )


def is_suppressed(domain: str) -> bool:
    domain = str(domain or "").strip().lower()
    if not domain or is_protected_domain(domain):
        return False
    return domain in load_suppressed_domains()


def _write_entries(entries: dict[str, dict[str, Any]]) -> None:
    from atomic_json import atomic_write_json

    SUPPRESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(SUPPRESSION_PATH, {"domains": entries}, sort_keys=True)


def suppress_domain(domain: str, *, reason: str = "", added_by: str = "") -> None:
    domain = str(domain or "").strip().lower()
    if not domain:
        raise ValueError("domain is required")
    if is_protected_domain(domain):
        raise ValueError(f"{domain} is a freemail, court or chambers domain and cannot be suppressed")
    entries = load_suppressed_domains()
    entries[domain] = {
        "reason": str(reason or "").strip()[:300],
        "added_by": str(added_by or "").strip()[:100],
        "added_utc": _now_iso(),
    }
    _write_entries(entries)


def unsuppress_domain(domain: str) -> bool:
    domain = str(domain or "").strip().lower()
    entries = load_suppressed_domains()
    if domain not in entries:
        return False
    del entries[domain]
    _write_entries(entries)
    return True


def _seed_cli() -> int:
    if len(sys.argv) < 3 or sys.argv[1] != "add":
        print(f"usage: {sys.argv[0]} add <domain> [reason]", file=sys.stderr)
        return 2
    domain = sys.argv[2]
    reason = " ".join(sys.argv[3:])
    suppress_domain(domain, reason=reason, added_by="cli")
    print(f"suppressed: {domain}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_seed_cli())
