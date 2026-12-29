#!/usr/bin/env python3
"CLI: ``python3 tools/agwu/snapshot.py \"<client or matter>\" [--json]``."
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from agwu.matter_snapshot import MatterSnapshot, matter_snapshot


def render(snap: MatterSnapshot) -> str:
    lines = [f"{snap.status.upper()}: {snap.query}"]
    if snap.matter_id:
        lines.append(f"matter {snap.matter_id} ({'closed' if snap.closed else 'open'}): {snap.client_name}")
    for cand in snap.candidates:
        lines.append(f"  candidate matter {cand['matter_id']}: {cand['client_name']} (closed: {cand['closed']})")
    if snap.folder:
        lines.append("folder: " + ", ".join(f"{k}={v}" for k, v in snap.folder.items() if v))
    for name, info in snap.markers.items():
        lines.append(f"marker {name}: " + ", ".join(f"{k}={v}" for k, v in info.items() if v))
    lines += [f"to check: {reason}" for reason in snap.to_check]
    lines += [f"note: {note}" for note in snap.notes]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    snap = matter_snapshot(args.query, caller="agwu.snapshot_cli")
    print(json.dumps(snap.as_dict(), indent=2) if args.json else render(snap))
    return 0 if snap.status == "matched" else 1


if __name__ == "__main__":
    raise SystemExit(main())
