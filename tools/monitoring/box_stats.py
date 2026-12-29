#!/usr/bin/env python3
"Box stats: CPU, RAM, storage, swap and zram for the box this runs on."
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import socket
import sys
import time
import urllib.request
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from atomic_json import atomic_write_json

REPO_ROOT = Path(__file__).resolve().parents[2]
TELEMETRY = REPO_ROOT / "telemetry"
BOXES = {"dev": "dev box", "prod": "production box"}
GIB = 1024**3


def snapshot_path(box: str, root: Path | None = None) -> Path:
    return (root or TELEMETRY) / f"box-stats-{box}.json"


def parse_meminfo(text: str) -> dict[str, int]:
    "``/proc/meminfo`` as bytes by key (the file's kB figures times 1024)."
    out: dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if key and parts and parts[0].isdigit():
            out[key.strip()] = int(parts[0]) * (1024 if len(parts) > 1 else 1)
    return out


def parse_loadavg(text: str) -> tuple[float, float, float]:
    parts = text.split()
    try:
        return float(parts[0]), float(parts[1]), float(parts[2])
    except (IndexError, ValueError):
        return 0.0, 0.0, 0.0


def parse_cpu_times(stat_text: str) -> tuple[int, int]:
    "(busy, total) jiffies from the aggregate ``cpu`` line of ``/proc/stat``."
    for line in stat_text.splitlines():
        if line.startswith("cpu "):
            vals = [int(v) for v in line.split()[1:] if v.isdigit()]
            if len(vals) < 4:
                break
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            total = sum(vals[:8])
            return total - idle, total
    return 0, 0


def cpu_busy_percent(first: tuple[int, int], second: tuple[int, int]) -> float | None:
    "Busy % between two samples, or None when the counters did not advance."
    dtotal = second[1] - first[1]
    if dtotal <= 0:
        return None
    return round(100.0 * max(0, second[0] - first[0]) / dtotal, 1)


def parse_mm_stat(text: str) -> tuple[int, int, int]:
    "(original, compressed, memory used) bytes from a zram ``mm_stat`` line."
    parts = text.split()
    try:
        return int(parts[0]), int(parts[1]), int(parts[2])
    except (IndexError, ValueError):
        return 0, 0, 0


def read_zram(sys_block: Path = Path("/sys/block")) -> list[dict]:
    devices: list[dict] = []
    try:
        names = sorted(p.name for p in sys_block.glob("zram*"))
    except OSError:
        return devices
    for name in names:
        base = sys_block / name
        try:
            disksize = int((base / "disksize").read_text().strip())
            orig, compr, used = parse_mm_stat((base / "mm_stat").read_text())
        except (OSError, ValueError):
            continue
        devices.append(
            {
                "name": name,
                "size_bytes": disksize,
                "data_bytes": orig,
                "compressed_bytes": compr,
                "memory_bytes": used,
                "ratio": round(orig / compr, 2) if compr > 0 else None,
            }
        )
    return devices


def storage_for(path: str = "/") -> dict:
    st = os.statvfs(path)
    used = (st.f_blocks - st.f_bfree) * st.f_frsize
    avail = st.f_bavail * st.f_frsize
    return storage_from_numbers(used, avail)


def storage_from_numbers(used: int, avail: int) -> dict:
    denom = used + avail
    return {
        "used_bytes": used,
        "free_bytes": avail,
        "total_bytes": denom,
        "used_percent": round(100.0 * used / denom, 1) if denom > 0 else None,
    }


def build_snapshot(
    box: str,
    *,
    meminfo: str,
    loadavg: str,
    cpu_busy: float | None,
    cpu_count: int,
    storage: dict,
    zram: list[dict],
    now: dt.datetime,
) -> dict:
    mem = parse_meminfo(meminfo)
    total = mem.get("MemTotal", 0)
    avail = mem.get("MemAvailable", mem.get("MemFree", 0))
    swap_total = mem.get("SwapTotal", 0)
    swap_used = max(0, swap_total - mem.get("SwapFree", 0))
    l1, l5, l15 = parse_loadavg(loadavg)
    return {
        "box": box,
        "host": socket.gethostname()[:40],
        "generated_at": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
        "cpu": {"load_1": l1, "load_5": l5, "load_15": l15, "cores": cpu_count, "busy_percent": cpu_busy},
        "ram": {
            "total_bytes": total,
            "available_bytes": avail,
            "used_bytes": max(0, total - avail),
            "used_percent": round(100.0 * (total - avail) / total, 1) if total else None,
        },
        "storage": storage,
        "swap": {
            "total_bytes": swap_total,
            "used_bytes": swap_used,
            "used_percent": round(100.0 * swap_used / swap_total, 1) if swap_total else None,
        },
        "zram": zram,
    }


def collect(box: str, *, sample_seconds: float = 1.0, sleep: Callable[[float], None] = time.sleep) -> dict:
    "Collect this box's numbers now. The CPU busy figure is a one-second sample."
    first = parse_cpu_times(Path("/proc/stat").read_text())
    sleep(sample_seconds)
    second = parse_cpu_times(Path("/proc/stat").read_text())
    return build_snapshot(
        box,
        meminfo=Path("/proc/meminfo").read_text(),
        loadavg=Path("/proc/loadavg").read_text(),
        cpu_busy=cpu_busy_percent(first, second),
        cpu_count=os.cpu_count() or 1,
        storage=storage_for("/"),
        zram=read_zram(),
        now=dt.datetime.now(dt.timezone.utc),
    )


def push(snapshot: dict, *, base_url: str, token: str, timeout: float = 15.0, route: str = "/monitor/box-stats") -> int:
    "POST the snapshot to the hub (``route``); returns the HTTP status."
    req = urllib.request.Request(
        base_url.rstrip("/") + route,
        data=json.dumps(snapshot).encode(),
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return int(resp.status)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="write this box's snapshot to telemetry/")
    c.add_argument("--box", choices=sorted(BOXES), required=True)
    c.add_argument("--out", type=Path)
    p = sub.add_parser("push", help="collect and POST to the hub (dev box)")
    p.add_argument("--box", choices=sorted(BOXES), default="dev")
    args = ap.parse_args(argv)
    snap = collect(args.box)
    if args.cmd == "collect":
        atomic_write_json(args.out or snapshot_path(args.box), snap)
        return 0
    token = os.getenv("CASEFORGE_BOX_STATS_TOKEN", "").strip()
    base = os.getenv("CASEFORGE_BOX_STATS_URL", "").strip()
    if not token or not base:
        print("box_stats push: CASEFORGE_BOX_STATS_URL and CASEFORGE_BOX_STATS_TOKEN must be set", file=sys.stderr)
        return 2
    try:
        code = push(snap, base_url=base, token=token)
    except Exception as exc:
        print(f"box_stats push failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0 if 200 <= code < 300 else 1


if __name__ == "__main__":
    raise SystemExit(main())
