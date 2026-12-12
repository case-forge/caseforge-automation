#!/usr/bin/env python3
"Who writes to the root disk: an hourly log of the drive's writes by service, with the live processes beside it."
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

CGROUP_ROOT = Path("/sys/fs/cgroup")
STATE_DIR = Path("/var/lib/caseforge")
STATE = STATE_DIR / "disk-writes-state.json"
LOG = STATE_DIR / "disk-writes.jsonl"
MAX_DEPTH = 4
TOP_CGROUPS = 12
TOP_PROCESSES = 8
KEEP_LINES = 24 * 120
GB = 1e9


def whole_disk_devno(device: str = "/") -> str:
    "``major:minor`` of the whole disk under the filesystem holding ``device`` (the cgroup counters are per whole disk)."
    st = os.stat(device)
    part = f"{os.major(st.st_dev)}:{os.minor(st.st_dev)}"
    link = Path("/sys/dev/block") / part
    if not link.exists():
        return part
    resolved = link.resolve()
    parent = resolved.parent
    if (parent / "dev").exists() and parent.name not in ("block", "devices"):
        return (parent / "dev").read_text().strip()
    return part


def parse_io_stat(text: str, devno: str) -> int:
    "The ``wbytes`` of one device in an ``io.stat`` file's text; 0 when the device is not listed."
    for line in text.splitlines():
        fields = line.split()
        if fields and fields[0] == devno:
            for field in fields[1:]:
                if field.startswith("wbytes="):
                    return int(field.split("=", 1)[1])
    return 0


def read_cgroups(root: Path, devno: str, max_depth: int = MAX_DEPTH) -> dict[str, int]:
    "Cumulative bytes written to the disk by each cgroup down to ``max_depth``; the root is keyed ``/``."
    out: dict[str, int] = {}
    root = Path(root)
    for current, dirs, files in os.walk(root):
        rel = Path(current).relative_to(root)
        depth = 0 if str(rel) == "." else len(rel.parts)
        if depth > max_depth:
            dirs[:] = []
            continue
        if "io.stat" in files:
            try:
                out["/" if depth == 0 else "/" + str(rel)] = parse_io_stat((Path(current) / "io.stat").read_text(), devno)
            except OSError:
                pass
    return out


def disk_name(devno: str, sys_block: Path = Path("/sys/dev/block")) -> str:
    "The kernel's name for a ``major:minor`` (``sda``), or empty when it cannot be resolved."
    link = sys_block / devno
    return link.resolve().name if link.exists() else ""


def read_partitions(diskstats: str, disk: str) -> dict[str, int]:
    "Cumulative bytes written per partition of ``disk``, from /proc/diskstats (sectors of 512 bytes)."
    out: dict[str, int] = {}
    for line in diskstats.splitlines():
        f = line.split()
        if disk and len(f) >= 10 and f[2] != disk and f[2].startswith(disk):
            out[f[2]] = int(f[9]) * 512
    return out


def read_processes(proc: Path = Path("/proc")) -> dict[str, dict[str, Any]]:
    "Live processes with their cumulative ``write_bytes``, keyed by pid and start time so a reused pid is not confused."
    out: dict[str, dict[str, Any]] = {}
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            io = (entry / "io").read_text()
            wb = int(re.search(r"^write_bytes:\s*(\d+)", io, re.M).group(1))
            stat = (entry / "stat").read_text()
            start = stat.rsplit(")", 1)[1].split()[19]
            comm = (entry / "comm").read_text().strip()
        except (OSError, AttributeError, IndexError, ValueError):
            continue
        out[f"{entry.name}:{start}"] = {"pid": int(entry.name), "comm": comm, "wbytes": wb}
    return out


def delta(now: dict[str, int], before: dict[str, int]) -> dict[str, int]:
    "Bytes since the last run, never negative (a cgroup that was removed, or a counter that restarted, counts as zero)."
    return {k: max(0, v - before.get(k, v)) for k, v in now.items()}


def build_record(
    *, at: float, interval: float, cgroups: dict[str, int], partitions: dict[str, int], processes: dict[str, dict[str, Any]], before: dict[str, Any]
) -> dict[str, Any]:
    cg = delta(cgroups, before.get("cgroups", {}))
    part = delta(partitions, before.get("partitions", {}))
    top_level = {k: v for k, v in cg.items() if k != "/" and k.count("/") == 1}
    root_total = cg.get("/", 0)
    prev_procs = before.get("processes", {})
    proc_deltas = []
    for key, p in processes.items():
        d = max(0, p["wbytes"] - prev_procs.get(key, {}).get("wbytes", p["wbytes"]))
        if d:
            proc_deltas.append({"pid": p["pid"], "comm": p["comm"], "gb": round(d / GB, 3)})
    proc_deltas.sort(key=lambda x: -x["gb"])
    ranked = sorted(((k, v) for k, v in cg.items() if k != "/" and v), key=lambda kv: -kv[1])[:TOP_CGROUPS]
    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(at)),
        "interval_s": round(interval),
        "disk_gb": round(root_total / GB, 3),
        "gb_per_day_at_this_rate": round(root_total / GB * 86400 / interval, 1) if interval > 0 else None,
        "partitions_gb": {k: round(v / GB, 3) for k, v in part.items() if v},
        "unclaimed_gb": round(max(0, root_total - sum(top_level.values())) / GB, 3),
        "cgroups": [{"path": k, "gb": round(v / GB, 3)} for k, v in ranked],
        "processes": proc_deltas[:TOP_PROCESSES],
    }


def snapshot_state(at: float, cgroups: dict[str, int], partitions: dict[str, int], processes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {"at": at, "cgroups": cgroups, "partitions": partitions, "processes": processes}


def append_log(path: Path, record: dict[str, Any], keep: int = KEEP_LINES) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text().splitlines() if path.exists() else []
    lines.append(json.dumps(record, sort_keys=True))
    path.write_text("\n".join(lines[-keep:]) + "\n")


def run(*, stdout_only: bool, cgroup_root: Path = CGROUP_ROOT, state: Path = STATE, log: Path = LOG, now: float | None = None) -> dict[str, Any] | None:
    now = time.time() if now is None else now
    devno = whole_disk_devno("/")
    cgroups = read_cgroups(cgroup_root, devno)
    partitions = read_partitions(Path("/proc/diskstats").read_text(), disk_name(devno))
    processes = read_processes()
    before: dict[str, Any] = {}
    try:
        before = json.loads(state.read_text())
    except (OSError, ValueError):
        pass
    record = None
    if before:
        record = build_record(at=now, interval=now - float(before.get("at", now)), cgroups=cgroups, partitions=partitions, processes=processes, before=before)
    if not stdout_only:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps(snapshot_state(now, cgroups, partitions, processes)))
        if record:
            append_log(log, record)
    return record


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--stdout", action="store_true", help="print the record; write no state and no log")
    args = ap.parse_args(argv)
    record = run(stdout_only=args.stdout)
    if args.stdout:
        print(json.dumps(record, indent=1) if record else "no earlier sample to compare with: run it once with state, or twice")
    return 0


if __name__ == "__main__":
    sys.exit(main())
