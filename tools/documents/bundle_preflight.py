#!/usr/bin/env python3
"Bundle preflight: what is really in a matter folder now, against what a bundle holds. Read-only, live."
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

BUNDLE_KINDS = ("court_orders", "other_sides_docs", "clients_docs", "preliminary_docs", "hearing")


def _norm(name: str) -> str:
    stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", str(name or ""))
    return re.sub(r"[^a-z0-9]+", " ", stem.lower()).strip()


def manifest_names(manifest: dict[str, Any]) -> set[str]:
    return {_norm(f.get("filename", "")) for s in manifest.get("sections", []) for f in s.get("files", []) if f.get("filename")}


def compare(live: list[dict[str, Any]], names: set[str], *, now: dt.datetime, since_days: int) -> dict[str, Any]:
    "``live`` rows are ``{\"folder\", \"name\", \"modified\"}``. Pure, so it is testable without Graph."
    live_norm = {_norm(r["name"]) for r in live}
    missing = [r for r in live if _norm(r["name"]) not in names] if names else []
    gone = sorted(n for n in names if n not in live_norm)
    cutoff = now - dt.timedelta(days=since_days)
    recent = sorted(
        (r for r in live if r.get("modified") and dt.datetime.fromisoformat(str(r["modified"]).replace("Z", "+00:00")) >= cutoff),
        key=lambda r: r["modified"], reverse=True,
    )
    return {"missing": missing, "gone": gone, "recent": recent}


def live_files(matter_path: str) -> tuple[list[dict[str, Any]], list[str]]:
    "Files in each bundle-relevant subfolder of the matter folder, read live. Also returns the folder names scanned."
    import graph_files

    token = graph_files.token()
    rows: list[dict[str, Any]] = []
    scanned: list[str] = []
    for item in graph_files.list_children(matter_path, token).get("value", []):
        if not item.get("folder") or graph_files.folder_kind(str(item.get("name"))).kind not in BUNDLE_KINDS:
            continue
        scanned.append(str(item["name"]))
        for child in graph_files.list_children(f"{matter_path.rstrip('/')}/{item['name']}", token).get("value", []):
            if child.get("file"):
                rows.append({"folder": item["name"], "name": child.get("name", ""), "modified": child.get("lastModifiedDateTime", "")})
    return rows, scanned


def index_disagrees(matter_path: str, live_count: int) -> str:
    "A sentence when the local index holds a different number of files in those folders, else empty."
    try:
        import ops_db

        like = matter_path.rstrip("/").replace("%", "\\%").replace("_", "\\_") + "/%"
        with ops_db.connect() as conn:
            n = conn.execute(
                "SELECT COUNT(*) FROM onedrive_items WHERE item_type = 'file' AND deleted_at_utc IS NULL AND path LIKE ? ESCAPE '\\' "
                "AND path NOT LIKE '%/Correspondence%' AND path NOT LIKE '%/Attendance%'", (like,),
            ).fetchone()[0]
    except Exception:
        return "the local index could not be read"
    return "" if n >= live_count else f"the local index holds {n} files under this matter against {live_count} live in the bundle folders: it is stale, do not rely on it"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("matter_path")
    parser.add_argument("--manifest")
    parser.add_argument("--since-days", type=int, default=14)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    rows, scanned = live_files(args.matter_path)
    names = manifest_names(json.loads(Path(args.manifest).read_text())) if args.manifest else set()
    out = compare(rows, names, now=dt.datetime.now(dt.timezone.utc), since_days=args.since_days)
    out.update(scanned_folders=scanned, live_files=len(rows), index_warning=index_disagrees(args.matter_path, len(rows)))
    if args.json:
        print(json.dumps(out, indent=2))
        return 0
    print(f"{len(rows)} files live in {len(scanned)} bundle folders: {', '.join(scanned) or 'none found'}")
    if out["index_warning"]:
        print(f"WARNING: {out['index_warning']}")
    for label, key in (("Not in the manifest", "missing"), ("Recently changed", "recent")):
        if args.manifest or key == "recent":
            print(f"\n{label} ({len(out[key])}):")
            for r in out[key]:
                print(f"  {r['folder']}/{r['name']}  {str(r['modified'])[:16]}")
    if args.manifest:
        print(f"\nIn the manifest but not live ({len(out['gone'])}):")
        for n in out["gone"]:
            print(f"  {n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
