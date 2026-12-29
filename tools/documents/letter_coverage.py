#!/usr/bin/env python3
"Which matters already have an opening, court outcome, or closing letter."
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import firm_profile
import ops_db

DEFAULT_OPS_DB = ops_db.configured_ops_db_path() or REPO_ROOT / "ops" / "caseforge-ops.sqlite3"

LIVE_BASE = firm_profile.load_profile().library_root

FALLBACK_ROOTS = [
    "Clients - NMO-CAO",
    "Clients - Care-Proceedings",
    "Clients - Jordan",
    "Clients - Immigration",
    "Clients - Sam",
    "Clients-Divorce-Financial",
    "2A-Z - Housing",
    "Clients-Robin",
]

CONCLUDED_PATTERNS = [
    re.compile(r"\bconcluded\b", re.IGNORECASE),
    re.compile(r"\bcompleted(?:\s+cases?)?\b", re.IGNORECASE),
    re.compile(r"\bclosed\b", re.IGNORECASE),
    re.compile(r"\barchiv(?:e|ed)\b", re.IGNORECASE),
]

from documents.letters import kinds as letter_kinds

DOCUMENT_SUFFIXES = (".docx", ".doc", ".pdf", ".rtf", ".odt")

TEMPLATE_WORDS = ("template", "blank")


@dataclass
class MatterLetters:
    matter_folder: str
    root: str
    name: str
    found: dict[str, list[str]] = field(default_factory=dict)
    concluded: bool = False

    def has(self, kind: str) -> bool:
        return bool(self.found.get(kind))

    def missing(self, kinds: list[str]) -> list[str]:
        return [k for k in kinds if not self.has(k)]


def _roots() -> list[str]:
    try:
        from graph_index import ROOTS

        return list(ROOTS)
    except Exception:
        return list(FALLBACK_ROOTS)


def _split_matter(path: str) -> tuple[str, str, str]:
    "(matter_folder, root, matter_name) for a file inside a matter folder."
    cleaned = str(path or "").replace("\\", "/").strip("/")
    marker = f"{LIVE_BASE}/"
    if not cleaned.startswith(marker):
        return ("", "", "")
    parts = [p for p in cleaned[len(marker):].split("/") if p]
    if len(parts) < 3 or parts[0] not in _roots():
        return ("", "", "")
    return (f"{LIVE_BASE}/{parts[0]}/{parts[1]}", parts[0], parts[1])


NON_MATTER_PATTERNS = [
    re.compile(r"^\d+[-\s]*templates?\b", re.IGNORECASE),
    re.compile(r"^\d+[-\s]*webinars?\b", re.IGNORECASE),
    re.compile(r"^templates?\b", re.IGNORECASE),
    re.compile(r"^_", re.IGNORECASE),
]


def _is_non_matter(matter_name: str) -> bool:
    return any(p.search(str(matter_name or "")) for p in NON_MATTER_PATTERNS)


def _is_concluded(matter_name: str, path: str) -> bool:
    haystack = f"{matter_name} {path}"
    return any(p.search(haystack) for p in CONCLUDED_PATTERNS)


def classify(name: str) -> str:
    "Which letter kind a filename represents, or \"\" for none."
    lowered = str(name or "").lower()
    if not lowered.endswith(DOCUMENT_SUFFIXES):
        return ""
    if any(w in letter_kinds.normalise_filename(lowered) for w in TEMPLATE_WORDS):
        return ""
    for kind in letter_kinds.KINDS:
        if letter_kinds.match_filename(kind, lowered):
            return kind
    return ""


def scan(db_path: Path, include_concluded: bool = False) -> list[MatterLetters]:
    if not db_path.exists():
        raise SystemExit(
            f"No OneDrive index at {db_path}. Build one with:\n"
            "  python3 tools/graph_index.py refresh"
        )
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT path, name FROM onedrive_items
            WHERE item_type = 'file' AND deleted_at_utc IS NULL
            """
        )
        rows = cur.fetchall()
    finally:
        conn.close()

    matters: dict[str, MatterLetters] = {}
    for path, name in rows:
        folder, root, matter_name = _split_matter(path)
        if not folder or _is_non_matter(matter_name):
            continue
        entry = matters.get(folder)
        if entry is None:
            entry = MatterLetters(
                matter_folder=folder,
                root=root,
                name=matter_name,
                concluded=_is_concluded(matter_name, path),
            )
            matters[folder] = entry
        kind = classify(name)
        if kind:
            entry.found.setdefault(kind, []).append(str(name))

    result = list(matters.values())
    if not include_concluded:
        result = [m for m in result if not m.concluded]
    return sorted(result, key=lambda m: (m.root, m.name.lower()))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DEFAULT_OPS_DB), help="ops sqlite path")
    ap.add_argument(
        "--kind",
        action="append",
        type=letter_kinds.resolve,
        help="letter kind(s) to report on; repeatable, default opening only. "
        "Canonical names opening/closing/court-outcome; aliases like mid and "
        "court_outcome resolve (documents.letters.kinds.ALIASES)",
    )
    ap.add_argument("--missing-only", action="store_true", help="only matters lacking the kind(s)")
    ap.add_argument("--have-only", action="store_true", help="only matters that already have them")
    ap.add_argument("--include-concluded", action="store_true", help="include concluded/archived folders")
    ap.add_argument("--name", help="filter to matter folder names containing this text")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    kinds = args.kind or ["opening"]
    matters = scan(Path(args.db), include_concluded=args.include_concluded)

    if args.name:
        needle = args.name.lower()
        matters = [m for m in matters if needle in m.name.lower()]

    if args.missing_only:
        matters = [m for m in matters if m.missing(kinds)]
    if args.have_only:
        matters = [m for m in matters if not m.missing(kinds)]

    if args.json:
        print(
            json.dumps(
                [
                    {
                        "matter_folder": m.matter_folder,
                        "root": m.root,
                        "name": m.name,
                        "concluded": m.concluded,
                        "have": {k: m.found.get(k, []) for k in kinds},
                        "missing": m.missing(kinds),
                    }
                    for m in matters
                ],
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    label = ", ".join(kinds)
    print(f"{len(matters)} matter(s) — reporting on: {label}")
    print()
    for m in matters:
        marks = []
        for k in kinds:
            marks.append(f"{k}={'yes' if m.has(k) else 'NO'}")
        print(f"  [{m.root}] {m.name}  ({', '.join(marks)})")
        for k in kinds:
            for f in m.found.get(k, [])[:3]:
                print(f"        {k}: {f}")
    print()
    print("summary:")
    for k in kinds:
        done = sum(1 for m in matters if m.has(k))
        print(f"  {k}: {done} present, {len(matters) - done} outstanding")
    print("Index freshness: python3 tools/graph_index.py refresh")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
