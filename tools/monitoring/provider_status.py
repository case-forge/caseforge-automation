#!/usr/bin/env python3
"Outside-service status: what each provider's OWN status page declares."
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from atomic_json import atomic_write_json

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = REPO_ROOT / "telemetry" / "provider-status.json"
TIMEOUT_SECONDS = 10
USER_AGENT = "CaseForge-status-check/1.0"

_RANK = {"outage": 3, "degraded": 2, "maintenance": 1, "operational": 0}

PROVIDERS: list[dict] = [
    {
        "key": "cloudflare", "name": "Cloudflare", "kind": "statuspage",
        "url": "https://www.cloudflarestatus.com/api/v2/summary.json",
        "watch": ["Tunnel", "Access", "DNS", "Pages", "Workers"],
    },
    {
        "key": "github", "name": "GitHub", "kind": "statuspage",
        "url": "https://www.githubstatus.com/api/v2/summary.json",
        "watch": ["Actions", "API Requests", "Git Operations", "Webhooks"],
    },
    {
        "key": "anthropic", "name": "Anthropic", "kind": "statuspage",
        "url": "https://status.claude.com/api/v2/summary.json",
        "watch": ["Claude API", "Claude Code"],
    },
    {
        "key": "openrouter", "name": "OpenRouter", "kind": "statuspage",
        "url": "https://status.openrouter.ai/api/v2/summary.json", "watch": [],
    },
    {
        "key": "azure", "name": "Microsoft Azure", "kind": "azure_rss",
        "url": "https://azure.status.microsoft/en-gb/status/feed/",
    },
    {
        "key": "telegram", "name": "Telegram", "kind": "none",
        "note": "Telegram publishes no official status feed.",
    },
]


def http_fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
        return resp.read().decode("utf-8", "replace")


def _component_state(status: str) -> str:
    return {
        "operational": "operational",
        "degraded_performance": "degraded",
        "partial_outage": "degraded",
        "major_outage": "outage",
        "under_maintenance": "maintenance",
    }.get(str(status), "unknown")


def _indicator_state(indicator: str) -> str:
    return {"none": "operational", "minor": "degraded", "major": "outage", "critical": "outage", "maintenance": "maintenance"}.get(
        str(indicator), "unknown"
    )


def parse_statuspage(text: str, watch: list[str] | None = None) -> dict:
    "Reduce a Statuspage ``summary.json``. Raises ValueError when it is not one."
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("status"), dict):
        raise ValueError("not a Statuspage summary")
    indicator = str(data["status"].get("indicator") or "")
    state = _indicator_state(indicator)
    if state == "unknown":
        raise ValueError("unrecognised indicator")
    watched = [
        c for c in data.get("components") or []
        if isinstance(c, dict) and not c.get("group") and watch and any(w.lower() in str(c.get("name", "")).lower() for w in watch)
    ]
    if watched:
        worst = max((_component_state(c.get("status")) for c in watched), key=lambda s: _RANK.get(s, 0))
        state = worst if worst in _RANK else state
    title = ""
    if state != "operational":
        for inc in data.get("incidents") or []:
            if isinstance(inc, dict) and inc.get("status") != "resolved" and inc.get("name"):
                title = str(inc["name"])
                break
        if not title:
            for m in data.get("scheduled_maintenances") or []:
                if isinstance(m, dict) and m.get("status") == "in_progress" and m.get("name"):
                    title = str(m["name"])
                    break
    if state == "operational":
        for m in data.get("scheduled_maintenances") or []:
            if isinstance(m, dict) and m.get("status") == "in_progress" and m.get("name"):
                state, title = "maintenance", str(m["name"])
                break
    return {"state": state, "title": title}


def parse_azure_feed(text: str) -> dict:
    "The Azure status RSS lists only active incidents: no items means operational."
    root = ET.fromstring(text)
    if not root.tag.endswith("rss") and not root.tag.endswith("feed"):
        raise ValueError("not a feed")
    titles = [
        (el.findtext("title") or "").strip()
        for el in root.iter()
        if el.tag in ("item", "{http://www.w3.org/2005/Atom}entry")
    ]
    titles = [t for t in titles if t]
    if not titles:
        return {"state": "operational", "title": ""}
    extra = f" (+{len(titles) - 1} more)" if len(titles) > 1 else ""
    return {"state": "degraded", "title": titles[0] + extra}


def check_provider(provider: dict, fetch: Callable[[str], str], now: dt.datetime) -> dict:
    row = {
        "key": provider["key"], "name": provider["name"], "state": "unknown", "title": "", "note": "",
        "checked_at": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    if provider["kind"] == "none":
        row["note"] = provider.get("note", "")
        return row
    try:
        text = fetch(provider["url"])
        parsed = parse_azure_feed(text) if provider["kind"] == "azure_rss" else parse_statuspage(text, provider.get("watch"))
        row.update(parsed)
    except Exception as exc:
        row["note"] = f"Could not check ({type(exc).__name__})"
    return row


def collect(fetch: Callable[[str], str] = http_fetch, now: dt.datetime | None = None, providers: list[dict] | None = None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    return {
        "generated_at": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
        "providers": [check_provider(p, fetch, now) for p in (providers or PROVIDERS)],
    }


KEY_URL = "https://openrouter.ai/api/v1/key"
SPEND_SNAPSHOT = REPO_ROOT / "telemetry" / "openrouter-key-spend.json"
SPEND_KEY_ENV = "OPENROUTER_API_KEY"


def parse_key_spend(text: str, now: dt.datetime) -> dict:
    "Numbers only from OpenRouter's ``GET /api/v1/key``: never the key or its label."
    data = json.loads(text).get("data")
    if not isinstance(data, dict):
        raise ValueError("no data")

    def num(name: str):
        v = data.get(name)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    return {
        "available": True,
        "generated_at": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
        "usage": num("usage"),
        "usage_daily": num("usage_daily"),
        "limit": num("limit"),
        "limit_remaining": num("limit_remaining"),
        "note": "",
    }


def collect_spend(key: str, fetch_with_key: Callable[[str, str], str], now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    if not key:
        return {"available": False, "generated_at": now.isoformat(timespec="seconds"), "note": "No key available to this collector"}
    try:
        return parse_key_spend(fetch_with_key(KEY_URL, key), now)
    except Exception as exc:
        return {"available": False, "generated_at": now.isoformat(timespec="seconds"), "note": f"Could not check ({type(exc).__name__})"}


def http_fetch_with_key(url: str, key: str) -> str:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
        return resp.read().decode("utf-8", "replace")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=SNAPSHOT)
    ap.add_argument("--spend-only", action="store_true", help="write the OpenRouter key spend snapshot (needs the key in the environment)")
    args = ap.parse_args(argv)
    if args.spend_only:
        import os

        atomic_write_json(SPEND_SNAPSHOT, collect_spend(os.environ.get(SPEND_KEY_ENV, ""), http_fetch_with_key))
        return 0
    atomic_write_json(args.out, collect())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
