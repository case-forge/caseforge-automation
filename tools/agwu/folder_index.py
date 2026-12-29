#!/usr/bin/env python3
"Agwu's folder index: one place to ask where a file or folder is, answered from the OneDrive index, never from Graph."
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ops_db

DEFAULT_MAX_AGE_MINUTES = 30

FOLDER_CODE_OF = {"NMO": "FLA", "OO": "FLA", "FLA": "FLA", "CAO": "CA", "PSO": "CA", "SIO": "CA", "CA": "CA"}
GROUP_WORDS = {"FLA": ("FLA", "NMO", "OO"), "CA": ("CA", "CAO", "PSO", "SIO")}


def _as_of(db_path: str | Path | None) -> str:
    with ops_db.connect(db_path) as conn:
        row = conn.execute("SELECT MAX(last_seen_utc) FROM onedrive_items WHERE deleted_at_utc IS NULL").fetchone()
    return str(row[0] or "") if row else ""


def _fresh(as_of: str, max_age_minutes: int, now: dt.datetime | None = None) -> bool:
    try:
        seen = dt.datetime.fromisoformat(as_of.replace("Z", "+00:00"))
    except ValueError:
        return False
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=dt.timezone.utc)
    return ((now or dt.datetime.now(dt.timezone.utc)) - seen) <= dt.timedelta(minutes=max_age_minutes)


def _answer(items: list[dict[str, Any]], db_path: str | Path | None, max_age_minutes: int, now: dt.datetime | None) -> dict[str, Any]:
    as_of = _as_of(db_path)
    return {
        "as_of": as_of,
        "fresh": _fresh(as_of, max_age_minutes, now),
        "items": [{k: i.get(k, "") for k in ("path", "name", "type", "modified", "item_id")} for i in items],
    }


def find(
    query: str,
    *,
    folders_only: bool = False,
    limit: int = 20,
    max_age_minutes: int = DEFAULT_MAX_AGE_MINUTES,
    db_path: str | Path | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    "Items whose name or path contains the words, best match first."
    items = ops_db.search_onedrive_items(query, folders_only=folders_only, limit=limit, db_path=db_path)
    return _answer(items, db_path, max_age_minutes, now)


def children(
    path: str,
    *,
    item_type: str = "",
    max_age_minutes: int = DEFAULT_MAX_AGE_MINUTES,
    db_path: str | Path | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    "The direct children of a folder as the index last saw them."
    items = ops_db.list_onedrive_children(parent_path=path, item_type=item_type, db_path=db_path)
    return _answer(items, db_path, max_age_minutes, now)


def status(*, db_path: str | Path | None = None, max_age_minutes: int = DEFAULT_MAX_AGE_MINUTES) -> dict[str, Any]:
    as_of = _as_of(db_path)
    return {"items": ops_db.count_onedrive_items(db_path=db_path), "as_of": as_of, "fresh": _fresh(as_of, max_age_minutes)}


def attendance_folders_of(matter_folder_id: str, drive_id: str, *, db_path: str | Path | None = None) -> list[dict[str, str]]:
    "The attendance notes folders a matter holds: its direct child folders that are attendance notes folders,"
    import graph_files
    from agwu.folder import attendance_group

    try:
        kids = ops_db.list_onedrive_children(drive_id=drive_id, parent_item_id=matter_folder_id, item_type="folder", db_path=db_path)
    except Exception:
        return []
    found = []
    for item in kids:
        name = str(item.get("name") or "")
        if graph_files.folder_kind(name).kind == "attendance_notes":
            found.append({"name": name, "code": {"nmo": "FLA", "cao": "CA"}.get(attendance_group(name), "")})
    return sorted(found, key=lambda f: f["name"].lower())


def child_folder_named(matter_folder_id: str, drive_id: str, name: str, *, db_path: str | Path | None = None) -> tuple[str, str]:
    "(item id, name) of the matter folder's direct child folder called ``name`` (case, spaces, hyphens and"
    import graph_files

    try:
        kids = ops_db.list_onedrive_children(drive_id=drive_id, parent_item_id=matter_folder_id, item_type="folder", db_path=db_path)
    except Exception:
        return "", ""
    want = graph_files._folder_words(name)
    for item in kids:
        have = graph_files._folder_words(str(item.get("name") or ""))
        if want and (have == want or have.startswith(want + " ")):
            return str(item.get("item_id") or ""), str(item.get("name") or "")
    return "", ""


def backfill_plan(*, db_path: str | Path | None = None) -> list[dict[str, str]]:
    "Dry run, writes nothing and names no client (a matter is a short hash of its folder id): what each matter"
    import graph_files
    from onboarding.pipeline.billed import path_is_billed

    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT parent_item_id, name, path, item_id, "
            "(SELECT COUNT(*) FROM onedrive_items c WHERE c.parent_item_id = f.item_id AND c.drive_id = f.drive_id "
            "AND c.deleted_at_utc IS NULL) FROM onedrive_items f WHERE deleted_at_utc IS NULL AND item_type = 'folder'"
            " AND (lower(name) LIKE '%attendance%' OR lower(name) LIKE '%court order%')"
        ).fetchall()
    by_parent: dict[str, list[str]] = defaultdict(list)
    sizes: dict[tuple[str, str], int] = {}
    billed: set[str] = set()
    for parent, name, path, _item, count in rows:
        by_parent[str(parent)].append(str(name))
        sizes[(str(parent), str(name))] = int(count or 0)
        if path_is_billed(str(path)):
            billed.add(str(parent))
    out: list[dict[str, str]] = []
    for parent, names in by_parent.items():
        for kind in ("attendance_notes", "court_orders"):
            coded = []
            for name in names:
                if graph_files.folder_kind(name).kind != kind:
                    continue
                m = re.search(r"\(([^)]*)\)", name)
                bare = False
                if not m:
                    m, bare = re.search(r"\b(nmo|oo|cao|pso|sio|fla)\b", name, re.I), True
                words = re.findall(r"[A-Z]+", (m.group(1) if m else "").upper())
                groups = sorted({FOLDER_CODE_OF[w] for w in words if w in FOLDER_CODE_OF})
                if groups:
                    coded.append((name, groups, words, bare))
            if not coded:
                continue
            targets: dict[str, list[str]] = defaultdict(list)
            for name, groups, _, _ in coded:
                for g in groups:
                    targets[g].append(name)
            if parent in billed:
                action = "skip: billed (untouched)"
            elif all(b for _, _, _, b in coded):
                action = "later: older bare-code name (template era), not one we added"
            elif all(len(g) == 1 and len(targets[g[0]]) == 1 for _, g, _, _ in coded):
                action = "rename" if any(set(w) - {"FLA", "CA"} for _, _, w, _ in coded) else "none"
            else:
                dup = next((ns for g, ns in targets.items() if len(ns) > 1), [])
                counts = [sizes.get((parent, n), 0) for n in dup]
                if dup and any(c == 0 for c in counts):
                    action = "merge: obvious, an empty folder to remove" + (" (all empty)" if all(c == 0 for c in counts) else "")
                else:
                    action = "merge: contents move (needs a person)"
            out.append({"matter": hashlib.sha1(parent.encode()).hexdigest()[:8], "kind": kind, "action": action,
                        "codes": ",".join(sorted({w for _, _, ws, _ in coded for w in ws}))})
    return out



def _live_root_mark() -> str:
    "The live clients folder's own name with a slash (``<library root's last segment>/``), from the firm profile."
    import firm_profile

    return firm_profile.load_profile().library_root.rstrip("/").rsplit("/", 1)[-1] + "/"


LIVE_ROOT_MARK = _live_root_mark()
APPLY_PHRASE = "RENAME THE CLIENT FOLDERS"
_SEP = r"[-\s_]+"
_CODES = "nmo|oo|cao|pso|sio|fla|ca"
_CODE_PART = rf"(?:{_SEP}(?:\((?P<p>[^)]*)\)|(?P<b>{_CODES})(?={_SEP})))?"
_ATTENDANCE_RE = re.compile(rf"^attendance(?:{_SEP}notes?)?{_CODE_PART}{_SEP}(?P<name>.+)$", re.I)
_COURT_ORDERS_RE = re.compile(rf"^court{_SEP}orders?{_CODE_PART}{_SEP}(?P<name>.+)$", re.I)
_CORRESPONDENCE_RE = re.compile(
    rf"^(?P<w>correspondences?){_SEP}with{_SEP}(?P<who>client|counsel|court|laa|other{_SEP}side|process{_SEP}server|others){_SEP}(?P<name>.+)$",
    re.I,
)
_INVOICES_RE = re.compile(rf"^(?P<w>invoices?){_SEP}and{_SEP}fee{_SEP}notes?{_SEP}(?P<name>.+)$", re.I)
_WHO = {"client": "Client", "counsel": "Counsel", "court": "Court", "laa": "LAA", "other-side": "Other-Side",
        "process-server": "Process-Server", "others": "Others"}
_CANDIDATE_RE = re.compile(r"(?i)^(attendance|court.?orders?|correspondence|invoice)")
_LEXCEL_RE = re.compile(rf"^(?:\d{{1,3}}[.\-\s]+)?lexcel{_SEP}docs?{_SEP}(?P<name>.+)$", re.I)
DEFAULT_RULES = ("attendance", "court_orders", "correspondence", "invoices")
_BATCH_RE = re.compile(r"(?i)concluded")


def _group_of(match: re.Match[str]) -> tuple[str, str]:
    "``(group, why)``: ``FLA`` or ``CA`` from the code the name carries, else ``\"\"`` and why not."
    text = (match.group("p") or match.group("b") or "").strip()
    if not text:
        return "", "uncoded: the folder names no order, so its group is not known from the name"
    words = [w for w in re.split(r"[-\s_]+", text.upper()) if w]
    if any(w not in FOLDER_CODE_OF for w in words):
        return "", "unknown order code in the name"
    groups = {FOLDER_CODE_OF[w] for w in words}
    if len(groups) == 2:
        return "", "needs a person: one folder for both groups (FLA and CA)"
    return groups.pop(), ""


def _rule_for(name: str) -> tuple[str, str, str, str]:
    "``(rule id, new name, NAME as written, why not)`` for a folder name; ``(\"\", \"\", \"\", \"\")`` when no rule reads it."
    found = _ATTENDANCE_RE.match(name)
    if found:
        group, why = _group_of(found)
        return "attendance", (f"Attendance-{group}-{found.group('name')}" if group else ""), found.group("name"), why
    found = _COURT_ORDERS_RE.match(name)
    if found:
        group, why = _group_of(found)
        return "court_orders", (f"Court-Orders-{group}-{found.group('name')}" if group else ""), found.group("name"), why
    found = _CORRESPONDENCE_RE.match(name)
    if found:
        who = _WHO[re.sub(_SEP, "-", found.group("who").lower())]
        return "correspondence", f"Correspondence-with-{who}-{found.group('name')}", found.group("name"), ""
    found = _INVOICES_RE.match(name)
    if found:
        return "invoices", f"Invoices-and-Fee-Notes-{found.group('name')}", found.group("name"), ""
    found = _LEXCEL_RE.match(name)
    if found:
        return "lexcel", f"Lexcel-Docs-{found.group('name')}", found.group("name"), ""
    return "", "", "", ""


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", str(text or "").lower()))


def _shape(name: str, client_name: str) -> str:
    "A folder name with the client's surname words written ``<NAME>``: what it looks like, not whose it is."
    mine = _tokens(client_name)
    out = []
    for part in re.split(r"([-\s_]+)", str(name or "")):
        words = _tokens(part)
        out.append("<NAME>" if words and words <= mine and not re.fullmatch(r"[-\s_]+", part) else part)
    return re.sub(r"(<NAME>)(?:[-\s_]+<NAME>)+", r"\1", "".join(out))


def rename_plan(*, db_path: str | Path | None = None, rules: tuple[str, ...] = DEFAULT_RULES) -> dict[str, Any]:
    "The dry-run plan for every live client folder. Writes nothing and calls nothing but the index."
    from onboarding.pipeline.billed import is_billed

    with ops_db.connect(db_path) as conn:
        folders = conn.execute(
            "SELECT item_id, drive_id, parent_item_id, name, path FROM onedrive_items "
            "WHERE deleted_at_utc IS NULL AND item_type = 'folder' AND path LIKE ?",
            (f"%{LIVE_ROOT_MARK}%",),
        ).fetchall()
        roots = {str(r[1]): str(r[0]) for r in conn.execute("SELECT matter_id, folder_item_id FROM matter_onedrive_roots").fetchall()}
    clients: dict[str, tuple[str, str, str]] = {}
    subs: list[tuple[str, str, str, str, str]] = []
    nested = 0
    for item_id, drive_id, parent, name, path in folders:
        rest = str(path).split(LIVE_ROOT_MARK, 1)[1].strip("/").split("/")
        offset = 1 if len(rest) > 1 and _BATCH_RE.search(rest[1]) else 0
        if len(rest) == 2 + offset:
            clients[str(item_id)] = (str(name), str(path), rest[0])
        elif len(rest) == 3 + offset:
            subs.append((str(item_id), str(drive_id), str(parent), str(name), str(path)))
        elif len(rest) > 3 + offset and _CANDIDATE_RE.match(str(name)):
            nested += 1
    siblings: dict[str, set[str]] = defaultdict(set)
    for _id, _drive, parent, name, _path in subs:
        siblings[parent].add(name.lower())
    billed_cache: dict[str, tuple[bool, str]] = {}
    rows: list[dict[str, Any]] = []
    unmatched: Counter = Counter()
    for item_id, drive_id, parent, name, path in subs:
        if parent not in clients:
            continue
        rule, new, written, why = _rule_for(name)
        if rule:
            if rule not in rules:
                continue
        elif tuple(rules) != DEFAULT_RULES or not _CANDIDATE_RE.match(name):
            continue
        client_name, client_path, book = clients[parent]
        row: dict[str, Any] = {
            "matter": hashlib.sha1(parent.encode()).hexdigest()[:8], "matter_id": roots.get(parent, ""), "book": book, "rule": rule,
            "concluded_batch": len(client_path.split(LIVE_ROOT_MARK, 1)[1].strip("/").split("/")) > 2,
            "item_id": item_id, "drive_id": drive_id, "parent_item_id": parent, "old": name, "new": new,
            "old_path": path, "new_path": f"{client_path}/{new}" if new else "", "action": "", "why": why,
            "old_shape": _shape(name, client_name), "new_shape": _shape(new, client_name) if new else "",
        }
        if not rule:
            row["action"] = "skip: no rule reads this name"
            unmatched[row["old_shape"]] += 1
        elif written and not (_tokens(written) and _tokens(written) <= _tokens(client_name)):
            row["action"] = "skip: the name carries a different surname from the client folder"
        else:
            if parent not in billed_cache:
                billed_cache[parent] = is_billed(roots.get(parent, ""), client_path, path)
            if billed_cache[parent][0]:
                row["action"], row["why"] = "skip: billed (untouched)", billed_cache[parent][1]
            elif not new:
                row["action"] = "needs a person: one folder for both groups" if why.startswith("needs a person") else "skip: " + why.split(":")[0]
            elif new == name:
                row["action"] = "none: already the target name"
            else:
                row["action"] = "rename"
        rows.append(row)
    by_target: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row["action"] in ("rename", "none: already the target name") and row["new"]:
            by_target[(row["parent_item_id"], row["new"].lower())].append(row)
    for (parent, target), group in by_target.items():
        renaming = [r for r in group if r["action"] == "rename"]
        already = any(r["action"].startswith("none") for r in group) or (target in siblings[parent] and not any(r["old"].lower() == target for r in group))
        if renaming and (len(renaming) > 1 or already):
            for r in renaming:
                r["action"] = "merge: needs a person (two folders for one name)" if len(renaming) > 1 else "merge: needs a person (the new name is already there)"
    counts: Counter = Counter(r["action"] for r in rows)
    per_rule: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        per_rule[r["rule"] or "none"][r["action"].split(" (")[0]] += 1
    shapes = Counter((r["old_shape"], r["new_shape"]) for r in rows if r["action"] == "rename")
    return {
        "rows": rows,
        "summary": {
            "candidates": len(rows),
            "renames": counts.get("rename", 0),
            "merges_for_a_person": sum(v for k, v in counts.items() if k.startswith("merge")),
            "billed_skipped": counts.get("skip: billed (untouched)", 0),
            "already_current": counts.get("none: already the target name", 0),
            "renames_in_concluded_batches": sum(1 for r in rows if r["action"] == "rename" and r["concluded_batch"]),
            "nested_not_under_a_client_folder": nested,
            "by_action": dict(counts),
            "by_rule": {k: dict(v) for k, v in per_rule.items()},
            "rename_shapes": [{"from": a, "to": b, "count": n} for (a, b), n in shapes.most_common()],
            "unmatched_shapes": [{"shape": k, "count": n} for k, n in unmatched.most_common(40)],
        },
    }


def apply_renames(*, by: str, phrase: str, limit: int = 25, db_path: str | Path | None = None) -> dict[str, Any]:
    "Make the planned renames, ``limit`` at a time, each through ``agwu.mover.apply_move`` (index checks, billed"
    if str(phrase or "") != APPLY_PHRASE:
        raise PermissionError(f"refused: an apply needs the owner's exact phrase ({APPLY_PHRASE!r}); nothing was renamed")
    from agwu import mover

    plan = rename_plan(db_path=db_path)
    done: list[dict[str, str]] = []
    with ops_db.connect(db_path) as conn:
        root_paths = {
            str(p).strip("/").lower()
            for (p,) in conn.execute(
                "SELECT i.path FROM matter_onedrive_roots r JOIN onedrive_items i "
                "ON i.drive_id = COALESCE(r.drive_id, '') AND i.item_id = r.folder_item_id WHERE i.deleted_at_utc IS NULL"
            ).fetchall()
        }
    for row in [r for r in plan["rows"] if r["action"] == "rename"][: max(1, int(limit))]:
        if str(row["old_path"]).strip("/").lower() in root_paths:
            return {"renamed": done, "stopped": {"matter": row["matter"], "why": "the folder is a matter's recorded root; not renamed"}}
        try:
            made = mover.apply_move(row["old_path"], row["new_path"], by, db_path=db_path)
        except ValueError as exc:
            return {"renamed": done, "stopped": {"matter": row["matter"], "why": str(exc)}}
        done.append({"matter": row["matter"], "rule": row["rule"], "item_id": str(made.get("item_id", ""))})
    return {"renamed": done, "stopped": None}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find")
    f.add_argument("query")
    f.add_argument("--folders", action="store_true")
    f.add_argument("--limit", type=int, default=20)
    c = sub.add_parser("children")
    c.add_argument("path")
    sub.add_parser("status")
    sub.add_parser("an-backfill-plan")
    rp = sub.add_parser("rename-plan", help="dry run: the one table of folder renames for every live client; writes nothing")
    rp.add_argument("--out", help="write the full plan (with names) to this file, outside the repo")
    rp.add_argument("--only", choices=("lexcel",), help="limit the dry run to one rule: lexcel = 001. Lexcel Docs - NAME to Lexcel-Docs-NAME (no apply exists for it)")
    ra = sub.add_parser("rename-apply", help="OFF unless given the owner's exact phrase: make the planned renames, --limit at a time")
    ra.add_argument("--by", required=True)
    ra.add_argument("--phrase", default="")
    ra.add_argument("--limit", type=int, default=25)
    args = parser.parse_args(argv)
    if args.cmd == "find":
        out = find(args.query, folders_only=args.folders, limit=args.limit)
    elif args.cmd == "children":
        out = children(args.path)
    elif args.cmd == "rename-plan":
        plan = rename_plan(rules=("lexcel",) if args.only == "lexcel" else DEFAULT_RULES)
        if args.out:
            from atomic_json import atomic_write_json

            atomic_write_json(args.out, plan["rows"], indent=1)
        print(json.dumps(plan["summary"], indent=1))
        sample = [r for r in plan["rows"] if r["action"] == "rename"]
        for r in sample[:: max(1, len(sample) // 8)][:8]:
            print(f"{r['matter']}  {r['old_shape']}  ->  {r['new_shape']}")
        return 0
    elif args.cmd == "rename-apply":
        try:
            out = apply_renames(by=args.by, phrase=args.phrase, limit=args.limit)
        except PermissionError as exc:
            print(exc)
            return 2
    elif args.cmd == "an-backfill-plan":
        rows = backfill_plan()
        for r in sorted(rows, key=lambda r: (r["action"], r["matter"])):
            print(r["matter"], r["kind"], r["codes"], r["action"])
        print(len(rows), "folder sets;", sum(r["action"] == "rename" for r in rows), "renames;",
              sum(r["action"].startswith("merge: obvious") for r in rows), "obvious merges;",
              sum(r["action"].startswith("merge: contents") for r in rows), "need a person;",
              sum(r["action"].startswith("later") for r in rows), "older-style, left for later")
        return 0
    else:
        out = status()
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
