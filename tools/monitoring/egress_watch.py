#!/usr/bin/env python3
"Amadioha egress watch: learn where the production box talks to, and flag a new place that takes data."

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import os
import re
import subprocess
import sys
from pathlib import Path

LEARN_DAYS = 7
ALERT_BYTES = 20 * 1024 * 1024
FORGET_DAYS = 90
EXIT_FLAGGED = 3

_FIELD = re.compile(r"\b(src|dst|sport|dport|bytes)=(\S+)")


def parse_flows(text: str) -> list[dict]:
    "One dict per flow, from the first (originating) direction of each conntrack line."
    flows = []
    for line in text.splitlines():
        proto = line.split(None, 1)[0] if line.strip() else ""
        if proto not in {"tcp", "udp"}:
            continue
        seen: dict[str, str] = {}
        for key, value in _FIELD.findall(line):
            seen.setdefault(key, value)
        if "src" in seen and "dst" in seen:
            flows.append({
                "proto": proto,
                "src": seen["src"],
                "dst": seen["dst"],
                "dport": seen.get("dport", ""),
                "bytes_out": int(seen["bytes"]) if seen.get("bytes", "").isdigit() else 0,
            })
    return flows


def _address(value: str):
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def outbound_by_destination(flows: list[dict]) -> dict[str, dict]:
    "Group flows the box started towards a public address: {dst: {\"bytes\": n, \"ports\": [...]}}."
    grouped: dict[str, dict] = {}
    for flow in flows:
        src, dst = _address(flow["src"]), _address(flow["dst"])
        if src is None or dst is None or src.is_global or not dst.is_global:
            continue
        entry = grouped.setdefault(str(dst), {"bytes": 0, "ports": set()})
        entry["bytes"] += flow["bytes_out"]
        if flow["dport"]:
            entry["ports"].add(f'{flow["proto"]}/{flow["dport"]}')
    return {dst: {"bytes": e["bytes"], "ports": sorted(e["ports"])} for dst, e in grouped.items()}


def update(state: dict, current: dict[str, dict], now: dt.datetime) -> tuple[dict, list[dict], list[dict]]:
    "Fold one pass into the state. Returns (state, new_destinations, flagged)."
    stamp = now.isoformat(timespec="seconds")
    started = dt.datetime.fromisoformat(state.setdefault("started", stamp))
    learning = now < started + dt.timedelta(days=LEARN_DAYS)
    known: dict = state.setdefault("destinations", {})
    new, flagged = [], []
    for dst, seen in current.items():
        record = known.get(dst)
        if record is None:
            record = known[dst] = {"first_seen": stamp, "ports": [], "alerted": False}
            new.append({"event": "new-destination", "dst": dst, "ports": seen["ports"], "at": stamp,
                        "learning": learning})
        record["last_seen"] = stamp
        record["ports"] = sorted(set(record["ports"]) | set(seen["ports"]))
        first = dt.datetime.fromisoformat(record["first_seen"])
        if not learning and first >= started + dt.timedelta(days=LEARN_DAYS) and not record["alerted"] \
                and seen["bytes"] >= ALERT_BYTES:
            record["alerted"] = True
            flagged.append({"event": "new-destination-large-upload", "dst": dst, "ports": seen["ports"],
                            "bytes_out": seen["bytes"], "at": stamp})
    cutoff = now - dt.timedelta(days=FORGET_DAYS)
    for dst in [d for d, r in known.items() if dt.datetime.fromisoformat(r["last_seen"]) < cutoff]:
        del known[dst]
    return state, new, flagged


def _read_conntrack() -> str:
    out = []
    for family in ("ipv4", "ipv6"):
        result = subprocess.run(["conntrack", "-L", "-f", family], capture_output=True, text=True, timeout=20)
        out.append(result.stdout)
    return "\n".join(out)


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    state_path = args.state_dir / "state.json"
    state, new, flagged = update(_load(state_path), outbound_by_destination(parse_flows(_read_conntrack())), now)
    for event in new + flagged:
        print(json.dumps(event, sort_keys=True))
    if not args.dry_run:
        args.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_suffix(".tmp")
        payload = json.dumps(state, sort_keys=True)
        tmp.write_text(payload)
        os.replace(tmp, state_path)
        with (args.state_dir / "events.jsonl").open("a") as handle:
            for event in new + flagged:
                handle.write(json.dumps(event, sort_keys=True) + "\n")
    return EXIT_FLAGGED if flagged else 0


if __name__ == "__main__":
    sys.exit(main())
