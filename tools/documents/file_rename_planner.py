#!/usr/bin/env python3
"Dry-run planner: propose house-format names for attendance notes and saved emails. It never renames anything."
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import firm_profile

AN_KIND = "attendance_note"
EMAIL_KIND = "saved_email"
MAX_SUFFIX = 9
FIRM_DOMAINS = firm_profile.load_base_profile().firm_domains

HOUSE_AN_RE = re.compile(r"^\d{2}\.\d{1,2}\.\d{1,2}-AN-.+\.docx$", re.IGNORECASE)
OLD_AN_RE = re.compile(r"^AN\((\d{2})\.(\d{2})\.(\d{2})\)\(([^()]*)\)-(.+)-([^-()]+)\.docx$", re.IGNORECASE)
HOUSE_EMAIL_RE = re.compile(r"^\d+-(?:in|out|mail)-\d{2}\.\d{1,2}\.\d{1,2}-\d{4}-.+-[^-]+\.pdf$", re.IGNORECASE)
OLD_EMAIL_RE = re.compile(
    r"^(\d+)\. (in|out) (\d{4})-(\d{2})-(\d{2}) (\d{4}) (.+?) - (.+)\.pdf$", re.IGNORECASE
)

ModelFn = Callable[[str, dict[str, Any], str], dict[str, Any]]
BilledFn = Callable[[str, str], tuple[bool, str]]


@dataclass
class Proposal:
    old_name: str
    new_name: str
    status: str
    reason: str = ""
    folder: str = ""
    kind: str = ""
    collision: bool = False


def short_date(day: dt.date) -> str:
    "Year first, no leading zero on month or day: ``26.6.6``."
    return f"{day.year % 100:02d}.{day.month}.{day.day}"


def subject_stem(subject: str) -> str:
    text = subject.replace("\xa0", " ").strip()
    while True:
        updated = re.sub(r"^(re|fw|fwd):\s*", "", text, flags=re.IGNORECASE).strip()
        if updated == text:
            break
        text = updated
    text = re.sub(r"[^A-Za-z0-9]+", "-", text.lower()).strip("-")
    return text[:70].strip("-")


def _safe(value: str) -> str:
    return "".join(ch for ch in str(value) if ch not in '<>:"/\\|?*').strip()


def _parse_date(text: str) -> dt.date | None:
    "A date in one of a few written shapes; ``None`` when none parses as a real date."
    for pattern, fmt in (
        (r"\b(\d{4}-\d{2}-\d{2})\b", "%Y-%m-%d"),
        (r"\b(\d{1,2}\.\d{1,2}\.\d{4})\b", "%d.%m.%Y"),
        (r"\b(\d{1,2}\.\d{1,2}\.\d{2})\b", "%d.%m.%y"),
        (r"\b(\d{1,2}/\d{1,2}/\d{4})\b", "%d/%m/%Y"),
        (r"\b(\d{1,2} [A-Za-z]{3,9} \d{4})\b", "%d %B %Y"),
    ):
        for found in re.finditer(pattern, text):
            raw = found.group(1)
            for variant in (fmt, fmt.replace("%B", "%b")):
                try:
                    return dt.datetime.strptime(raw, variant).date()
                except ValueError:
                    continue
    return None


def _header_value(excerpt: str, *labels: str) -> str:
    for line in excerpt.splitlines():
        for label in labels:
            found = re.match(rf"^\s*{label}\s*:\s*(.+?)\s*$", line, re.IGNORECASE)
            if found:
                return found.group(1)
    return ""


def _surname(record: dict[str, Any], fallback: str = "") -> str:
    return _safe(str(record.get("surname") or fallback)).upper()


def _plan_an(record: dict[str, Any], excerpt: str, model_fn: ModelFn | None) -> tuple[str, str]:
    "``(new_name, \"\")`` or ``(\"\", reason)``."
    name = record["name"]
    old = OLD_AN_RE.match(name)
    day: dt.date | None = None
    caller = description = ""
    surname = _surname(record)
    if old:
        dd, mm, yy = (int(part) for part in old.group(1, 2, 3))
        try:
            day = dt.date(2000 + yy, mm, dd)
        except ValueError:
            return "", f"the date in the name ({old.group(1)}.{old.group(2)}.{old.group(3)}) is not a real date"
        caller, description = old.group(4).strip(), old.group(5).strip()
        surname = surname or _safe(old.group(6)).upper()
    else:
        date_text = _header_value(excerpt, "Date")
        day = _parse_date(date_text) if date_text else None
        caller = _header_value(excerpt, "Caller")
        description = _header_value(excerpt, "Description")
    if model_fn and not (day and caller and description):
        day, caller, description = _model_fill(AN_KIND, record, excerpt, model_fn, day, caller, description)
    missing = [label for label, value in (("date", day), ("caller", caller), ("description", description), ("surname", surname)) if not value]
    if missing:
        return "", "the file does not state its " + ", ".join(missing) + "; not guessed"
    assert day is not None
    return f"{short_date(day)}-AN-{_safe(caller)}-{_safe(description)}-{surname}.docx", ""


def _model_fill(kind: str, record: dict[str, Any], excerpt: str, model_fn: ModelFn,
                day: dt.date | None, caller: str, description: str) -> tuple[dt.date | None, str, str]:
    "Take a model's answer only where the excerpt backs it up; anything else is dropped."
    try:
        answer = model_fn(kind, record, excerpt) or {}
    except Exception:
        return day, caller, description
    lowered = excerpt.lower()
    if not day and answer.get("date"):
        guess = _parse_date(str(answer["date"]))
        if guess and _parse_date(excerpt) == guess:
            day = guess
    if not caller and str(answer.get("caller", "")).strip().lower() in lowered and answer.get("caller"):
        caller = str(answer["caller"]).strip()
    if not description and str(answer.get("description", "")).strip().lower() in lowered and answer.get("description"):
        description = str(answer["description"]).strip()
    return day, caller, description


def _plan_email(record: dict[str, Any], excerpt: str, model_fn: ModelFn | None) -> tuple[dict[str, Any] | None, str]:
    "Parts of the new name (seq filled by the caller) or a reason it is unreadable."
    name = record["name"]
    old = OLD_EMAIL_RE.match(name)
    surname = _surname(record)
    if old:
        seq, direction = int(old.group(1)), old.group(2).lower()
        try:
            day = dt.date(int(old.group(3)), int(old.group(4)), int(old.group(5)))
        except ValueError:
            return None, "the date in the name is not a real date"
        stamp = old.group(6)
        stem = subject_stem(old.group(7))
        surname = surname or _safe(old.group(8)).upper()
        parts = {"seq": seq, "direction": direction, "day": day, "time": stamp, "stem": stem, "surname": surname}
    else:
        sent = _header_value(excerpt, "Sent", "Date")
        day = _parse_date(sent) if sent else None
        clock = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", sent)
        subject = _header_value(excerpt, "Subject")
        sender = _header_value(excerpt, "From").lower()
        direction = ""
        if sender:
            direction = "out" if any(dom in sender for dom in FIRM_DOMAINS) else "in"
        if model_fn and not (day and clock and subject):
            day, subject = _model_email(record, excerpt, model_fn, day, subject)
        missing = [label for label, value in (("date", day), ("time", clock), ("subject", subject), ("sender", direction), ("surname", surname)) if not value]
        if missing:
            return None, "the file does not state its " + ", ".join(missing) + "; not guessed"
        assert day is not None and clock is not None
        parts = {"seq": record.get("seq"), "direction": direction, "day": day,
                 "time": f"{int(clock.group(1)):02d}{clock.group(2)}", "stem": subject_stem(subject), "surname": surname}
    if not parts["stem"] or not parts["surname"]:
        return None, "the file does not state its subject or surname; not guessed"
    return parts, ""


def _model_email(record: dict[str, Any], excerpt: str, model_fn: ModelFn, day: dt.date | None, subject: str):
    try:
        answer = model_fn(EMAIL_KIND, record, excerpt) or {}
    except Exception:
        return day, subject
    if not day and answer.get("date"):
        guess = _parse_date(str(answer["date"]))
        if guess and _parse_date(excerpt) == guess:
            day = guess
    claimed = str(answer.get("subject", "")).strip()
    if not subject and claimed and claimed.lower() in excerpt.lower():
        subject = claimed
    return day, subject


def _default_billed(matter_id: str, folder: str) -> tuple[bool, str]:
    from onboarding.pipeline.billed import is_billed

    return is_billed(matter_id, folder)


def _with_suffix(name: str, number: int) -> str:
    stem, dot, ext = name.rpartition(".")
    return f"{stem}-{number}{dot}{ext}"


def plan(
    records: Iterable[dict[str, Any]],
    *,
    billed_fn: BilledFn | None = None,
    model_fn: ModelFn | None = None,
) -> list[Proposal]:
    "One ``Proposal`` per record, in a fixed order (folder, then old name). Nothing is written."
    billed_check = billed_fn or _default_billed
    rows = sorted((dict(r) for r in records), key=lambda r: (str(r.get("folder", "")), str(r["name"])))
    out: list[Proposal] = []
    taken: dict[tuple[str, str], int] = {}
    emails: list[tuple[Proposal, dict[str, Any]]] = []
    highest_seq: dict[str, int] = {}
    for record in rows:
        name, folder = str(record["name"]), str(record.get("folder", ""))
        kind = str(record.get("kind") or "")
        if kind not in (AN_KIND, EMAIL_KIND):
            kind = AN_KIND if name.lower().endswith(".docx") else EMAIL_KIND if name.lower().endswith(".pdf") else ""
        base = Proposal(old_name=name, new_name="", status="UNREADABLE", folder=folder, kind=kind)
        out.append(base)
        if not kind:
            base.reason = "not an attendance note (.docx) or a saved email (.pdf)"
            continue
        is_billed, why = billed_check(str(record.get("matter_id", "")), folder)
        if is_billed:
            base.status, base.reason = "BILLED", why or "billed matter"
            continue
        if (kind == AN_KIND and HOUSE_AN_RE.match(name)) or (kind == EMAIL_KIND and HOUSE_EMAIL_RE.match(name)):
            base.status, base.reason = "SKIP", "already in house format"
            taken[(folder, name.lower())] = 1
            seq = re.match(r"^(\d+)-", name)
            if seq:
                highest_seq[folder] = max(highest_seq.get(folder, 0), int(seq.group(1)))
            continue
        excerpt = str(record.get("excerpt", ""))
        if kind == AN_KIND:
            new, reason = _plan_an(record, excerpt, model_fn)
            if not new:
                base.reason = reason
                continue
            base.new_name, base.status = new, "RENAME"
        else:
            parts, reason = _plan_email(record, excerpt, model_fn)
            if parts is None:
                base.reason = reason
                continue
            base.status = "RENAME"
            emails.append((base, parts))
    for folder in sorted({p.folder for p, _ in emails}):
        batch = [(p, parts) for p, parts in emails if p.folder == folder]
        nxt = highest_seq.get(folder, 0)
        for p, parts in sorted(batch, key=lambda item: (item[1]["day"], item[1]["time"], item[0].old_name)):
            if not parts.get("seq"):
                nxt += 1
                parts["seq"] = nxt
            p.new_name = f"{parts['seq']}-{parts['direction']}-{short_date(parts['day'])}-{parts['time']}-{parts['stem']}-{parts['surname']}.pdf"
    for p in out:
        if p.status != "RENAME":
            continue
        key = (p.folder, p.new_name.lower())
        if key in taken:
            for number in range(2, MAX_SUFFIX + 1):
                candidate = _with_suffix(p.new_name, number)
                if (p.folder, candidate.lower()) not in taken:
                    p.new_name, p.collision = candidate, True
                    p.reason = "another file takes the same new name; suffix added"
                    break
            else:
                p.new_name, p.status, p.reason = "", "UNREADABLE", f"more than {MAX_SUFFIX} files share this new name"
                continue
        taken[(p.folder, p.new_name.lower())] = 1
    return out


def model_backend_fn(role: str = "extract") -> ModelFn:
    "The one way a model is used: through ``model_backend.run_text``. Never passed by default."
    def _call(kind: str, record: dict[str, Any], excerpt: str) -> dict[str, Any]:
        import model_backend

        prompt = (
            "From this text only, return JSON with the keys date (YYYY-MM-DD), caller, description, subject. "
            "Use an empty string for anything the text does not state. Do not guess.\n\n" + excerpt[:4000]
        )
        raw = model_backend.run_text(role, prompt)
        found = re.search(r"\{.*\}", raw or "", re.DOTALL)
        return json.loads(found.group(0)) if found else {}

    return _call


def render(proposals: list[Proposal]) -> str:
    lines = []
    for p in proposals:
        if p.status == "RENAME":
            lines.append(f"RENAME{' (collision)' if p.collision else ''}: {p.old_name} -> {p.new_name}")
        else:
            lines.append(f"{p.status}: {p.old_name} ({p.reason})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("records", help="JSON list of {name, folder, kind, modified, excerpt, matter_id, surname}")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    proposals = plan(json.loads(Path(args.records).read_text(encoding="utf-8")))
    print(json.dumps([asdict(p) for p in proposals], indent=2) if args.json else render(proposals))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
