from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable, Sequence

DESTINATIONS: tuple[str, ...] = (
    "Client",
    "Counsel",
    "Court",
    "Legal Aid",
    "Other Side",
    "Process Server",
    "Junk",
    "Other",
)
OTHER = "Other"

FROM_RESPONDENT = "From the respondent"

ROUTE_FOR_DESTINATION: dict[str, str] = {
    "Client": "Client",
    "Counsel": "Counsel",
    "Court": "Court",
    "Legal Aid": "Legal Aid Confirmation",
    "Other Side": "Other Side",
    "Process Server": "Process Server",
    "Junk": "Junk",
    "Other": "Review",
}

_DESTINATION_FOR_ROUTE: dict[str, str] = {
    "Client": "Client",
    "Complaints": "Client",
    "Counsel": "Counsel",
    "Court": "Court",
    "Legal Aid Confirmation": "Legal Aid",
    "CCMS Allocation": "Legal Aid",
    "Other Side": "Other Side",
    "Others": "Other",
    "Process Server": "Process Server",
    "ReferralPartner": "Process Server",
    "Junk": "Junk",
    "Work Experience": "Junk",
    "Review": "Other",
}

REMOVED_DESTINATIONS: tuple[str, ...] = (
    "GP",
    "School",
    "Police",
    "Hospital",
    "Drug Test Labs",
    "Contact Centre",
)

OTHER_TEXT_LIMIT = 80


def _key(value: Any) -> str:
    return re.sub(r"[\s_/-]+", " ", str(value or "")).strip().casefold()


def clean_other_text(value: Any) -> str:
    return " ".join(str(value or "").split())[:OTHER_TEXT_LIMIT]


def is_removed(route: Any, extra: Iterable[str] = ()) -> bool:
    wanted = _key(route)
    return bool(wanted) and wanted in {_key(name) for name in (*REMOVED_DESTINATIONS, *extra)}


def destination_for_route(route: Any, extra_removed: Iterable[str] = ()) -> tuple[str, str]:
    wanted = _key(route)
    for label in DESTINATIONS:
        if _key(label) == wanted:
            return label, ""
    for name, label in _DESTINATION_FOR_ROUTE.items():
        if _key(name) == wanted:
            return label, ""
    for name in (*REMOVED_DESTINATIONS, *extra_removed):
        if _key(name) == wanted:
            return OTHER, clean_other_text(name)
    return OTHER, ""


def destination_label(route: Any, extra_removed: Iterable[str] = ()) -> str:
    return destination_for_route(route, extra_removed)[0]


def route_for_destination(value: Any) -> str:
    wanted = _key(value)
    for label, route in ROUTE_FOR_DESTINATION.items():
        if _key(label) == wanted:
            return route
    return ""


def same_destination(a: Any, b: Any) -> bool:
    return destination_label(a) == destination_label(b)


def allowed_for_model() -> str:
    return "|".join(DESTINATIONS)



def sender_is_respondent(sender_addresses: Sequence[str], respondent_emails: Iterable[str]) -> bool:
    known = {str(a).strip().lower() for a in respondent_emails if str(a).strip()}
    return bool(known & {str(a).strip().lower() for a in sender_addresses if str(a).strip()})



LABEL_ROUTE_FIELDS = ("route", "also")
MIGRATED_KEY = "migrated_from"
BACKUP_SUFFIX = ".pre-destinations"


def migrate_label_row(row: dict[str, Any], extra_removed: Iterable[str] = ()) -> tuple[dict[str, Any], bool]:
    if MIGRATED_KEY in row:
        return row, False
    out = dict(row)
    original: dict[str, str] = {}
    for field in LABEL_ROUTE_FIELDS:
        value = str(out.get(field) or "")
        if value and is_removed(value, extra_removed):
            original[field] = value
            out[field] = OTHER
            if field == "route":
                out["other_text"] = clean_other_text(value)
    if not original:
        return row, False
    out[MIGRATED_KEY] = original
    return out, True


def revert_label_row(row: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    original = row.get(MIGRATED_KEY)
    if not isinstance(original, dict):
        return row, False
    out = {k: v for k, v in row.items() if k != MIGRATED_KEY}
    for field, value in original.items():
        out[field] = value
    if "route" in original:
        out.pop("other_text", None)
    return out, True


def _rewrite(path: Path, transform, *, dry_run: bool) -> dict[str, int]:
    counts = {"rows": 0, "changed": 0, "unreadable": 0}
    if not path.is_file():
        return counts
    lines_out: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        counts["rows"] += 1
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError("not an object")
        except ValueError:
            counts["unreadable"] += 1
            lines_out.append(line)
            continue
        new, changed = transform(row)
        counts["changed"] += int(changed)
        lines_out.append(json.dumps(new) if changed else line)
    if dry_run or not counts["changed"]:
        return counts
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
        os.chmod(backup, 0o600)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines_out) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return counts


def migrate_labels(path: Path, *, dry_run: bool = False, extra_removed: Iterable[str] = ()) -> dict[str, int]:
    extra = tuple(extra_removed)
    return _rewrite(Path(path), lambda row: migrate_label_row(row, extra), dry_run=dry_run)


def revert_labels(path: Path, *, dry_run: bool = False) -> dict[str, int]:
    return _rewrite(Path(path), revert_label_row, dry_run=dry_run)


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Move stored classifier labels for removed categories to Other, or put them back.")
    ap.add_argument("labels", help="path to labels.jsonl (use a copy first)")
    ap.add_argument("--revert", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    fn = revert_labels if args.revert else migrate_labels
    print(json.dumps(fn(Path(args.labels), dry_run=args.dry_run)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
