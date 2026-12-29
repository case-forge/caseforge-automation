#!/usr/bin/env python3
"Nightly audit of the client record against each client's referral intro: find what is missing, fill what can be proved, raise the rest."
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Protocol

TOOLS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from onboarding import intro_children

NOTICE_KIND = "field_audit"
TELEMETRY_ROOT_ENV = "CASEFORGE_TELEMETRY_ROOT"
FILL_FIELDS = {"dob_iso": "dob_iso", "phone_primary": "phone", "email_primary": "email"}
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}




def intro_dates(text: str) -> set[str]:
    "Every date the intro writes, read UK day-first, as ISO. A model's date is accepted only if it is in this set."
    flat = re.sub(r"\s+", " ", str(text or ""))
    found: set[str] = set()
    for d, m, y in re.findall(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s*[./\- ]\s*(\d{1,2})\s*[./\- ]\s*(\d{4})(?!\d)", flat):
        try:
            found.add(dt.date(int(y), int(m), int(d)).isoformat())
        except ValueError:
            pass
    for d, mon, y in re.findall(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s*(?:of\s+)?[./\- ]?\s*([A-Za-z]{3,9})\.?,?\s*[./\- ]?\s*(\d{4})(?!\d)", flat):
        month = _MONTHS.get(mon.lower()[:3])
        if month:
            try:
                found.add(dt.date(int(y), month, int(d)).isoformat())
            except ValueError:
                pass
    return found


def _digits(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def verified(column: str, value: Any, text: str) -> bool:
    "True when ``value`` for record ``column`` is written in the intro ``text``."
    value = str(value or "").strip()
    if not value:
        return False
    if column == "dob_iso":
        return value in intro_dates(text)
    if column == "phone_primary":
        digits = _digits(value)
        return len(digits) >= 10 and digits in _digits(text)
    if column == "email_primary":
        return value.lower() in str(text or "").lower()
    return False


def _tokens(name: Any) -> set[str]:
    return {w for w in re.sub(r"[^a-z\s'\-]", "", str(name or "").lower()).split() if w}


def names_conflict(record: Any, other: Any) -> bool:
    "Two names conflict when neither holds all the other's words: ``Alan Sample`` against ``Alan Leslie Sample`` is the"
    a, b = _tokens(record), _tokens(other)
    return bool(a and b) and not (a <= b or b <= a)




def _glossary() -> str:
    path = REPO_ROOT / "runtime-data" / "intro-abbreviations.json"
    try:
        entries = json.loads(path.read_text(encoding="utf-8")).get("entries", [])
    except (OSError, ValueError):
        entries = []
    return "\n".join(f"- {e.get('abbr')}: {e.get('meaning')} ({e.get('context', '')})" for e in entries)


def build_prompt(intro_text: str) -> str:
    return f"""You read one referral intro from referrer (a UK family-law referral partner) and extract every field into JSON.
The intro is filled in by hand, so wording varies. Use ONLY what the text states. If a value is not stated, use "" (or [] or false). Never guess, never invent, never copy a value from the other party.

GLOSSARY (the intro's labels and shorthand; in an intro "PR" is parental responsibility, never a person; "WH" is withheld):
{_glossary()}

DATES ARE UK, DAY FIRST. 03/05/2010 is 3 May 2010 = 2010-05-03. 11/12/2013 is 11 December 2013 = 2013-12-11. Never read a date month-first. A date may use a month name or abbreviation: 17/NOV/1991, 17 Nov 1991 and 17th November 1991 are all 1991-11-17. Output dob_iso as YYYY-MM-DD. If a date is incomplete leave dob_iso "" and say so in notes.

SPLITTING: names into first_name, middle_names, last_name; a double-barrelled surname stays whole in last_name; titles go in "title"; use sentence case. Addresses: split on the lines as written into address_lines (up to 4), the postcode (UK form, one space) only in "postcode", never in the lines; keep address_as_written exactly; if withheld (WH, C8) set address_withheld true and leave the lines empty.
CHILDREN: the CHILDREN field may list names and dates or only a number ("1", "3 - 2 PR"). Return ONE entry per child. If the text gives only a count, return that many entries with empty names and dates, with the raw text in notes. A "PR" marker is NEVER a child.
Anything stated that has no field goes in "other" under the intro's own label (lower snake case); anything you cannot place goes in "unplaced".

Return ONLY a JSON object with exactly these keys:
{{"applicant": PARTY, "respondent": PARTY, "children": [{{"first_name":"","middle_names":"","last_name":"","dob_iso":"","parental_responsibility":"","notes":""}}],
 "children_count_stated": "", "other": {{}}, "unplaced": [], "notes": []}}
where PARTY is {{"title":"","full_name":"","first_name":"","middle_names":"","last_name":"","dob_iso":"","phone":"","email":"","address_as_written":"","address_lines":[],"postcode":"","address_withheld":false}}.

INTRO TEXT:

{intro_text}"""


def model_read(intro_text: str) -> dict[str, Any] | None:
    "The intro read by the ``intro_audit`` role's model on OpenRouter (zero data retention, as every unattended casework call). None"
    try:
        import model_backend
        import model_registry

        answer = model_backend.run_model(model_registry.ROLE_INTRO_AUDIT, build_prompt(intro_text), backend="openrouter", timeout=120)
        if not answer.ok:
            return None
        found = re.search(r"\{.*\}", str(answer.text or ""), re.S)
        data = json.loads(found.group(0) if found else "")
        return data if isinstance(data, dict) else None
    except Exception:
        return None




class Writer(Protocol):
    def fill_party(self, matter_id: str, role: str, party_id: str, column: str, value: str) -> None: ...
    def add_child(self, matter_id: str, first: str, middle: str, last: str, dob_iso: str) -> None: ...
    def notify(self, matter_id: str, client_name: str, title: str, detail: str, dedupe_key: str) -> None: ...


def _intro_party(det: dict[str, Any], role: str) -> dict[str, Any]:
    return dict(det.get(role) or {})


def _gaps(parties: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    return [(role, col) for role, row in parties.items() for col in FILL_FIELDS if not str(row.get(col) or "").strip()]


def audit_matter(
    matter_id: str,
    parties: dict[str, dict[str, Any]],
    children: list[dict[str, Any]],
    intro_text: str,
    *,
    read: Callable[[str], dict[str, Any] | None],
    writer: Writer,
) -> dict[str, Any]:
    "Audit one client. ``parties`` maps ``applicant``/``respondent`` to a record row (``matter_party_id``, ``display_name``,"
    from onboarding import intro_fields

    report: dict[str, Any] = {"matter": str(matter_id), "filled": [], "proposed": [], "children_added": [], "placeholders_added": 0, "model_used": False}
    det = intro_fields.parse(intro_text)
    client = str((parties.get("applicant") or {}).get("display_name") or "")
    det_children = [c for c in intro_children.parse(intro_children.children_field(intro_text)) if not intro_children.is_marker_name(c.get("name"))]
    stated = intro_children.stated_child_count(intro_children.children_field(intro_text))

    got = read(intro_text)
    report["model_used"] = got is not None

    def candidate(role: str, col: str) -> str:
        "The intro's value for a record column: the model's if the intro writes it, else the deterministic reading's if it does."
        for source in ((got or {}).get(role) or {}, _intro_party(det, role)):
            value = str(source.get(FILL_FIELDS[col]) or "").strip()
            if value and verified(col, value, intro_text):
                return value
        return ""

    for role, col in _gaps(parties):
        value = candidate(role, col)
        if value:
            writer.fill_party(matter_id, role, str(parties[role]["matter_party_id"]), col, value)
            parties[role][col] = value
            report["filled"].append(f"{role}.{col}")

    record_named = [c for c in children if not intro_children.is_placeholder_child(c.get("child_name"))]
    model_children = [c for c in ((got or {}).get("children") or []) if isinstance(c, dict)]
    target = max(len(det_children), stated or 0, len(model_children))

    for role, row in parties.items():
        for col in FILL_FIELDS:
            have, there = str(row.get(col) or "").strip(), candidate(role, col)
            if not (have and there):
                continue
            different = have.lower() != there.lower() if col in ("email_primary", "dob_iso") else _digits(have) != _digits(there)
            if different:
                report["proposed"].append(f"{role}.{col}")
                writer.notify(matter_id, client, f"Check the {role}'s {col.replace('_primary', '').replace('_iso', '')}",
                              f"The record has {have}; the intro writes {there}. Change it only if the intro is right: python3 tools/onboarding/field_audit.py set --matter {matter_id} --party {role} --field {col} --value {there} --by NAME --reason TEXT",
                              f"{NOTICE_KIND}:{matter_id}:{role}.{col}:{there}")
        intro_name = ((got or {}).get(role) or {}).get("full_name")
        if intro_name and all(w in intro_text.lower() for w in _tokens(intro_name)) and names_conflict(row.get("display_name"), intro_name):
            report["proposed"].append(f"{role}.name")
            writer.notify(matter_id, client, f"Check the {role}'s name", f"The record has {row.get('display_name')}; the intro reads {intro_name}.", f"{NOTICE_KIND}:{matter_id}:{role}.display_name:{intro_name}")

    have_keys = {intro_children.compact(c.get("child_name")) for c in record_named}
    lower_text = intro_text.lower()
    named: list[tuple[str, str, str, str]] = []
    for child in model_children:
        first, middle, last = (str(child.get(k) or "").strip() for k in ("first_name", "middle_names", "last_name"))
        words = " ".join(w for w in (first, middle, last) if w).split()
        if first and words and all(w.lower() in lower_text for w in words) and not intro_children.is_marker_name(first):
            dob = str(child.get("dob_iso") or "")
            named.append((first, middle, last, dob if dob and dob in intro_dates(intro_text) else ""))
    if not named and got is None:
        for child in det_children:
            words = str(child.get("name") or "").split()
            if words and child.get("dob"):
                named.append((words[0], " ".join(words[1:-1]), words[-1] if len(words) > 1 else "", str(child.get("dob") or "")))
    added = 0
    for first, middle, last, dob in named:
        key = intro_children.compact(" ".join(w for w in (first, middle, last) if w))
        if key not in have_keys:
            writer.add_child(matter_id, first.title(), middle.title(), last.title(), dob)
            report["children_added"].append("named")
            have_keys.add(key)
            added += 1
    def _same(col: str, a: str, b: str) -> bool:
        return a.lower() == b.lower() if col in ("email_primary", "dob_iso") else _digits(a) == _digits(b)

    shadow: dict[str, str] = {}
    for role in parties:
        for col, key in FILL_FIELDS.items():
            det_v = str(_intro_party(det, role).get(key) or "").strip()
            det_v = det_v if det_v and verified(col, det_v, intro_text) else ""
            model_v = str(((got or {}).get(role) or {}).get(key) or "").strip()
            model_v = model_v if model_v and verified(col, model_v, intro_text) else ""
            shadow[f"{role}.{col}"] = ("agree" if _same(col, det_v, model_v) else "disagree") if det_v and model_v else "model_only" if model_v else "det_only" if det_v else "neither"
    if got is not None:
        det_n, model_n = max(len(det_children), stated or 0), len(model_children)
        shadow["children.count"] = ("agree" if det_n == model_n else "disagree") if det_n and model_n else "model_only" if model_n else "det_only" if det_n else "neither"
    report["shadow"] = shadow
    existing = len(children) + added
    for number in range(existing + 1, target + 1):
        used = {intro_children.placeholder_child_name(n) for n in range(1, number)}
        placeholder = intro_children.placeholder_child_name(number)
        if placeholder in used or any(str(c.get("child_name") or "").lower() == placeholder.lower() for c in children):
            continue
        writer.add_child(matter_id, "Unnamed", "child", str(number), "")
        report["placeholders_added"] += 1
    return report




def telemetry_path(day: dt.date | None = None) -> Path:
    root = Path(os.environ.get(TELEMETRY_ROOT_ENV) or REPO_ROOT / "telemetry") / "field-audit"
    root.mkdir(parents=True, exist_ok=True)
    from london_time import london_today

    return root / f"{(day or london_today()).isoformat()}.jsonl"


def log_line(row: dict[str, Any]) -> None:
    "One line: matter id, field, kind, who. Never a value."
    row = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), **row}
    with telemetry_path().open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")


class DryWriter:
    "Records nothing and writes nothing: a report-only run."

    def fill_party(self, matter_id, role, party_id, column, value):
        pass

    def add_child(self, matter_id, first, middle, last, dob_iso):
        pass

    def notify(self, matter_id, client_name, title, detail, dedupe_key):
        pass


class RecordWriter:
    "Writes through the record's own functions (``clientdb_sql.update_party`` / ``add_child``) and ``robot_notices``."

    def fill_party(self, matter_id, role, party_id, column, value):
        import clientdb_sql

        clientdb_sql.update_party(party_id, {column: value})
        log_line({"matter": matter_id, "kind": "filled", "field": f"{role}.{column}", "by": "field-audit"})

    def add_child(self, matter_id, first, middle, last, dob_iso):
        import clientdb_sql

        fields = {"name_first": first, "name_middle": middle, "name_last": last}
        if dob_iso:
            fields["dob_iso"] = dob_iso
        clientdb_sql.add_child(matter_id, fields)
        log_line({"matter": matter_id, "kind": "child_added", "placeholder": first == "Unnamed", "by": "field-audit"})

    def notify(self, matter_id, client_name, title, detail, dedupe_key):
        import robot_notices

        if robot_notices.ever_raised(dedupe_key):
            return
        robot_notices.add(NOTICE_KIND, title, detail, matter_id=str(matter_id), client_name=client_name, dedupe_key=dedupe_key)
        log_line({"matter": matter_id, "kind": "notice", "title": title.split(" ", 3)[2] if len(title.split(" ")) > 2 else "", "by": "field-audit"})


def _graph(*args: str) -> str:
    return subprocess.run([sys.executable, str(TOOLS_DIR / "graph_files.py"), *args], capture_output=True, text=True, check=False, timeout=180).stdout


def _list_names(path: str) -> list[str]:
    for _ in range(3):
        out = _graph("list", path)
        if '"name"' in out:
            return re.findall(r'"name": "([^"]+)"', out)
        time.sleep(2)
    return []


def fetch_intro(folder: str) -> str:
    "The text of the client's ``intro.SURNAME.pdf`` from Preliminary Docs, or \"\" when there is none or it has no text layer."
    prelim = next((n for n in _list_names(folder) if n.startswith("Preliminary-Docs-")), "")
    if not prelim:
        return ""
    intro = next((n for n in _list_names(f"{folder}/{prelim}") if re.match(r"intro\..+\.pdf$", n)), "")
    if not intro:
        return ""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="field-audit-") as tmp:
        dest = Path(tmp) / "intro.pdf"
        _graph("download", f"{folder}/{prelim}/{intro}", "--out", str(dest))
        if not dest.exists():
            return ""
        text = subprocess.run(["pdftotext", "-layout", str(dest), "-"], capture_output=True, text=True, check=False, timeout=60).stdout
    return text if len(text.strip()) > 200 else ""


def open_matters(only: list[str] | None = None) -> list[tuple[str, str]]:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT matter_id, live_matter_folder FROM dbo.matters WHERE live_matter_folder IS NOT NULL AND closed_at IS NULL ORDER BY matter_id DESC")
        rows = [(str(r[0]), str(r[1])) for r in cur.fetchall()]
    return [r for r in rows if not only or r[0] in only]


def load_record(matter_id: str) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT matter_party_id, role, display_name, dob_iso, phone_primary, email_primary FROM dbo.matter_parties WHERE matter_id = ?", (matter_id,))
        parties = {str(r[1]).lower(): {"matter_party_id": r[0], "display_name": r[2], "dob_iso": r[3], "phone_primary": r[4], "email_primary": r[5]} for r in cur.fetchall()}
    return {k: v for k, v in parties.items() if k in ("applicant", "respondent")}, [dict(c) for c in clientdb_sql.list_children(matter_id)]


def run(apply: bool, only: list[str] | None = None, limit: int | None = None) -> dict[str, Any]:
    writer: Writer = RecordWriter() if apply else DryWriter()
    shadow_totals: dict[str, dict[str, int]] = {}
    totals: dict[str, int] = {"matters": 0, "no_intro": 0, "filled": 0, "proposed": 0, "children_added": 0, "placeholders_added": 0, "model_calls": 0, "errors": 0}
    for matter_id, folder in open_matters(only)[: limit or None]:
        totals["matters"] += 1
        try:
            text = fetch_intro(folder)
            if not text:
                totals["no_intro"] += 1
                continue
            parties, children = load_record(matter_id)
            if "applicant" not in parties:
                continue
            report = audit_matter(matter_id, parties, children, text, read=model_read, writer=writer)
        except Exception as exc:
            totals["errors"] += 1
            log_line({"matter": matter_id, "kind": "error", "error": type(exc).__name__})
            continue
        totals["filled"] += len(report["filled"])
        totals["proposed"] += len(report["proposed"])
        totals["children_added"] += len(report["children_added"])
        totals["placeholders_added"] += report["placeholders_added"]
        totals["model_calls"] += 1 if report["model_used"] else 0
        for field, outcome in (report.get("shadow") or {}).items():
            bucket = shadow_totals.setdefault(field, {})
            bucket[outcome] = bucket.get(outcome, 0) + 1
    if apply:
        log_line({"kind": "shadow", "counts": shadow_totals, "by": "field-audit"})
        text = digest_text(totals)
        if text:
            try:
                from monitoring import telegram_secretary_alert

                telegram_secretary_alert.send_secretary_alert(text)
            except Exception:
                pass
    return totals


def overwrite(matter_id: str, role: str, column: str, value: str, by: str, reason: str) -> dict[str, Any]:
    "A person's deliberate overwrite of one party field, logged with who and why. The audit never does this itself."
    if column not in FILL_FIELDS and column not in ("display_name", "address_text"):
        raise SystemExit(f"field must be one of {sorted([*FILL_FIELDS, 'display_name', 'address_text'])}")
    if not by.strip() or not reason.strip():
        raise SystemExit("--by and --reason are required")
    import clientdb_sql

    parties, _ = load_record(matter_id)
    party = parties.get(role)
    if not party:
        raise SystemExit(f"matter {matter_id} has no {role}")
    clientdb_sql.update_party(str(party["matter_party_id"]), {column: value})
    log_line({"matter": matter_id, "kind": "overwrite", "field": f"{role}.{column}", "by": by.strip(), "reason": reason.strip()[:200]})
    return {"ok": True, "matter": matter_id, "field": f"{role}.{column}"}


def proposals() -> list[dict[str, Any]]:
    "The open ``field_audit`` notices: ``notice_id``, ``matter_id``, ``title``, ``detail``."
    import robot_notices

    return [n for n in robot_notices.list_open(limit=500) if n.get("kind") == NOTICE_KIND]


def _open_notice(notice_id: str) -> dict[str, Any]:
    "The open field_audit notice whose id starts with ``notice_id`` (the list prints the first 12 characters)."
    found = [n for n in proposals() if str(n["notice_id"]).startswith(str(notice_id).strip()) and str(notice_id).strip()]
    if len(found) != 1:
        raise SystemExit("no such open field_audit notice" if not found else "that prefix matches more than one notice; type more of it")
    return found[0]


def accept(notice_id: str, by: str) -> dict[str, Any]:
    "Write the intro's value from one proposal (logged with who) and close the notice."
    import robot_notices

    notice = _open_notice(notice_id)
    notice_id = str(notice["notice_id"])
    parts = str(notice.get("dedupe_key") or "").split(":", 3)
    if len(parts) != 4 or "." not in parts[2] or not parts[3]:
        raise SystemExit("this notice carries no value to write; use 'set'")
    matter, (role, column), value = parts[1], parts[2].split(".", 1), parts[3]
    result = overwrite(matter, role, column, value, by, f"accepted audit proposal {notice_id[:8]}")
    robot_notices.dismiss(notice_id, by)
    return result


def reject(notice_id: str, by: str, reason: str) -> dict[str, Any]:
    "Close one proposal without writing anything. The same proposal is never raised again."
    import robot_notices

    notice = _open_notice(notice_id)
    notice_id = str(notice["notice_id"])
    if not by.strip() or not reason.strip():
        raise SystemExit("--by and --reason are required")
    robot_notices.dismiss(notice_id, by)
    log_line({"matter": notice.get("matter_id"), "kind": "rejected", "by": by.strip(), "reason": reason.strip()[:200]})
    return {"ok": True}


SHADOW_DAYS = 30
SHADOW_MIN_MATCH = 0.98
SHADOW_MIN_COVERAGE = 0.90


def shadow_report(days: int = SHADOW_DAYS, today: dt.date | None = None) -> dict[str, Any]:
    "The deterministic reader against the model over the nightly shadow lines: per field match and coverage, the days of data, and a"
    from london_time import london_today

    today = today or london_today()
    root = Path(os.environ.get(TELEMETRY_ROOT_ENV) or REPO_ROOT / "telemetry") / "field-audit"
    totals: dict[str, dict[str, int]] = {}
    first: dt.date | None = None
    for path in sorted(root.glob("*.jsonl")) if root.exists() else []:
        try:
            day = dt.date.fromisoformat(path.stem)
        except ValueError:
            continue
        if (today - day).days > days + 1:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("kind") != "shadow":
                continue
            first = day if first is None or day < first else first
            for field, counts in (row.get("counts") or {}).items():
                bucket = totals.setdefault(field, {})
                for outcome, n in counts.items():
                    bucket[outcome] = bucket.get(outcome, 0) + int(n)
    fields: dict[str, dict[str, Any]] = {}
    failing: list[str] = []
    for field, c in sorted(totals.items()):
        both, model = c.get("agree", 0) + c.get("disagree", 0), c.get("agree", 0) + c.get("disagree", 0) + c.get("model_only", 0)
        match = c.get("agree", 0) / both if both else None
        coverage = both / model if model else None
        fields[field] = {"match": match, "coverage": coverage, **c}
        if (match is not None and match < SHADOW_MIN_MATCH) or (coverage is not None and coverage < SHADOW_MIN_COVERAGE):
            failing.append(field)
    age = (today - first).days if first else 0
    verdict = "too early" if age < days else ("drop" if failing else "keep")
    return {"days_of_data": age, "verdict": verdict, "failing_fields": failing, "fields": fields}


def digest_text(totals: dict[str, int]) -> str:
    "The one Telegram line after a night that changed something: counts only, no names."
    parts = []
    if totals.get("filled"):
        parts.append(f"filled {totals['filled']} empty field(s)")
    if totals.get("children_added") or totals.get("placeholders_added"):
        parts.append(f"added {totals['children_added'] + totals['placeholders_added']} child row(s) ({totals['placeholders_added']} unnamed)")
    if totals.get("proposed"):
        parts.append(f"{totals['proposed']} difference(s) need your decision: field_audit.py proposals")
    if totals.get("errors"):
        parts.append(f"{totals['errors']} client(s) failed")
    return "Field audit: " + "; ".join(parts) + "." if parts else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    run_p = sub.add_parser("run", help="audit every open client with an intro (report only without --apply)")
    run_p.add_argument("--apply", action="store_true")
    run_p.add_argument("--matter", action="append")
    run_p.add_argument("--limit", type=int)
    sub.add_parser("proposals", help="list the open differences the audit raised")
    sub.add_parser("shadow-report", help="the deterministic reader against the model, with the 30-day verdict")
    acc = sub.add_parser("accept", help="write the intro's value from one proposal and close it")
    acc.add_argument("--notice", required=True)
    acc.add_argument("--by", required=True)
    rej = sub.add_parser("reject", help="close one proposal without writing; it is never raised again")
    for name in ("notice", "by", "reason"):
        rej.add_argument(f"--{name}", required=True)
    set_p = sub.add_parser("set", help="overwrite one party field on purpose, logged")
    for name in ("matter", "party", "field", "value", "by", "reason"):
        set_p.add_argument(f"--{name}", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "run":
        print(json.dumps(run(args.apply, args.matter, args.limit)))
        return 0
    if args.cmd == "proposals":
        for n in proposals():
            print(f"{n['notice_id'][:12]}  matter {n['matter_id']}  {n['title']}\n    {n['detail'][:200]}")
        return 0
    if args.cmd == "shadow-report":
        print(json.dumps(shadow_report(), indent=1))
        return 0
    if args.cmd == "accept":
        print(json.dumps(accept(args.notice, args.by)))
        return 0
    if args.cmd == "reject":
        print(json.dumps(reject(args.notice, args.by, args.reason)))
        return 0
    print(json.dumps(overwrite(args.matter, args.party, args.field, args.value, args.by, args.reason)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
