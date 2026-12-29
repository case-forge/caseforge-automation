#!/usr/bin/env python3
"Amadioha: copy the Cloudflare account audit log into monthly files, nightly."

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

API = "https://api.cloudflare.com/client/v4"
USER_AGENT = "CaseForge-amadioha-audit/1.0"
PER_PAGE = 1000
MAX_PAGES = 50


def reduce_event(entry: dict) -> dict:
    "The kept fields of one audit entry. Old and new values are never copied."
    actor, resource, action = entry.get("actor") or {}, entry.get("resource") or {}, entry.get("action") or {}
    zone = entry.get("zone") or {}
    return {
        "id": entry.get("id"),
        "when": entry.get("when"),
        "action": action.get("type"),
        "result": action.get("result"),
        "actor_type": actor.get("type"),
        "actor_id": actor.get("id"),
        "actor_email": actor.get("email"),
        "actor_ip": actor.get("ip"),
        "resource_type": resource.get("type"),
        "resource_id": resource.get("id"),
        "zone": zone.get("name"),
    }


def fetch(headers: dict, account_id: str, since: dt.datetime, before: dt.datetime, opener=urllib.request.urlopen) -> list[dict]:
    "Every audit entry in the window, oldest first, following pages."
    out: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        query = urllib.parse.urlencode({"since": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                        "before": before.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                        "per_page": PER_PAGE, "page": page, "direction": "asc"})
        request = urllib.request.Request(f"{API}/accounts/{account_id}/audit_logs?{query}", headers=headers)
        with opener(request, timeout=60) as response:
            body = json.load(response)
        if not body.get("success"):
            raise RuntimeError("Cloudflare audit log request was refused")
        out.extend(body.get("result") or [])
        if len(body.get("result") or []) < PER_PAGE:
            return out
    raise RuntimeError(f"more than {MAX_PAGES * PER_PAGE} audit entries in the window; shorten --hours")


def month_file(out_dir: Path, when: str) -> Path:
    return out_dir / f"cloudflare-audit-{when[:7]}.jsonl"


def copied_ids(out_dir: Path) -> set[str]:
    ids: set[str] = set()
    for path in out_dir.glob("cloudflare-audit-*.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                ids.add(json.loads(line)["id"])
            except (ValueError, KeyError):
                continue
    return ids


def append_new(out_dir: Path, events: list[dict], dry_run: bool = False) -> int:
    "Append events whose id is not already copied. Returns how many were new."
    seen = copied_ids(out_dir) if out_dir.exists() else set()
    fresh = [e for e in events if e["id"] and e["id"] not in seen]
    if fresh and not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        for event in fresh:
            with month_file(out_dir, event["when"] or "unknown-00").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, sort_keys=True) + "\n")
    return len(fresh)


def _credentials() -> tuple[dict, str]:
    "The request headers (Bearer token) and the account id, both from Key Vault."
    import env_config

    token = env_config.get_secret("cloudflare-audit-token").reveal()
    account = env_config.get_secret("cloudflare-account-id").reveal().strip()
    return {"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}, account


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--hours", type=int, default=72)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    headers, account_id = _credentials()
    now = dt.datetime.now(dt.timezone.utc)
    entries = fetch(headers, account_id, now - dt.timedelta(hours=args.hours), now)
    added = append_new(args.out_dir, [reduce_event(e) for e in entries], args.dry_run)
    print(json.dumps({"entries": len(entries), "added": added, "dry_run": args.dry_run}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
