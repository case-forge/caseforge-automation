#!/usr/bin/env python3
"Reconcile what the intro, the witness statement and the FL401 say with what the database holds, and write the better facts."
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from onboarding import fact_sources, intro_children
from onboarding.fact_sources import SourceFact

ACTIONS = ("keep", "fill", "replace", "leave", "add")
DATE_COLUMNS = fact_sources.DATE_FIELDS
RANK = {"intro": 1, "fl401": 2, "statement": 3}

PROMPT = """You reconcile a UK family-law client record with facts read from the client's papers. You decide per field; you never invent.

DATABASE STATE (JSON):
{state}

PROPOSALS (each was verified: its evidence quote is in its source). "n" is the proposal number:
{proposals}

Rules you must follow:
- A child row whose name starts "Unnamed child" is a placeholder: the record knows a child exists but not the name. Fill it with the named
  child the proposals give (match by order, date of birth, sex). Never fill a placeholder with a child who is already named in another row.
- A child row whose name is a non-name ("None", "N/A", "Unknown") is also a placeholder.
- A child row named "PR" (or P.R., PR1) is a misread of parental responsibility: replace it with a real named child from a proposal if one
  fits, otherwise leave it.
- Replace an existing child name only when a proposal is the same child (same date of birth, or the same first name) with better spelling or
  a fuller name; the statement's spelling wins over the intro's. Otherwise keep.
- For a date field: fill if the record's is empty; replace only for a clearly better (as specific or more specific, from the statement or
  FL401) value; otherwise keep. When sources disagree and you are unsure, leave.
- A proposal child who matches no row and no placeholder remains may be added ("add") only if clearly a further child, not a respelling.
- Use only proposal numbers listed. Give a short reason (no more than 25 words, no quotes of names).

Reply with JSON only: a list of {{"field": "child" or one of {dates}, "action": one of {actions}, "row_id": <child row id or null>, "proposal": <n or null>, "reason": "..."}}.
Include one entry per child row and per date field.
"""




class ClientDbStore:
    "Reads the record and writes through ``clientdb_sql`` (the audited path). Tests substitute a fake with the same methods."

    def state(self, matter_id: str) -> dict[str, Any]:
        import clientdb_sql

        wanted = ("relationship_start", "relationship_end", "marriage_date", "divorce_date")
        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'matters'")
            have = {str(r[0]) for r in cur.fetchall()}
            cols = [c for c in wanted if c in have]
            row: dict[str, Any] = {}
            if cols:
                cur.execute(f"SELECT {', '.join(cols)} FROM dbo.matters WHERE matter_id = ?", (int(matter_id),))
                got = cur.fetchone()
                row = dict(zip(cols, got)) if got else {}
            cur.execute(
                "SELECT child_id, child_name, dob_iso, gender, parental_responsibility, notes "
                "FROM dbo.matter_children WHERE matter_id = ? ORDER BY child_id",
                (int(matter_id),),
            )
            kids = [dict(zip(("child_id", "child_name", "dob_iso", "gender", "parental_responsibility", "notes"), r)) for r in cur.fetchall()]
        return {
            "matter_id": str(matter_id),
            "columns_present": sorted(c for c in DATE_COLUMNS if c in have),
            "dates": {c: (row.get(c) or "") for c in DATE_COLUMNS},
            "orders": _orders(matter_id),
            "children": [{**k, "child_id": int(k["child_id"])} for k in kids],
        }

    def update_child(self, child_id: int, fields: dict[str, Any]) -> None:
        import clientdb_sql

        clientdb_sql.update_child(str(child_id), fields)

    def add_child(self, matter_id: str, fields: dict[str, Any]) -> None:
        import clientdb_sql

        clientdb_sql.add_child(matter_id, fields)

    def update_field(self, matter_id: str, field: str, value: str) -> None:
        import clientdb_sql

        clientdb_sql.update_editable_field(matter_id, field, value)


def _orders(matter_id: str) -> str:
    "The matter's order codes through the resolver; context for the model, never written."
    try:
        import matter_orders

        return " ".join(matter_orders.resolve_matter_orders(matter_id).codes)
    except Exception:
        return ""


def _acting(actor: str):
    import clientdb_sql

    return clientdb_sql.acting_as(actor)




def _words(name: Any) -> list[str]:
    return re.sub(r"[^a-z\s'\-]", "", str(name or "").lower()).split()


def same_child(row: Mapping[str, Any], fact: SourceFact) -> bool:
    "Whether a source child can be the record's child: the same date of birth, or the same first name (a spelling variation counts)."
    if row.get("dob_iso") and fact.dob:
        return str(row["dob_iso"]) == fact.dob
    a, b = _words(row.get("child_name")), _words(fact.value)
    if not a or not b:
        return False
    return a[0] == b[0] or difflib.SequenceMatcher(None, a[0], b[0]).ratio() >= 0.75


def strictly_better_name(old: str, new: SourceFact) -> bool:
    "Statement spelling wins over anything; FL401 and intro only by a fuller name that keeps the old words."
    if intro_children.compact(old) == intro_children.compact(new.value) and " ".join(old.split()) == " ".join(new.value.split()):
        return False
    if new.source == "statement":
        return True
    old_w, new_w = _words(old), _words(new.value)
    return len(new_w) > len(old_w) and all(w in new_w for w in old_w)


def date_replace_allowed(old: str, new: SourceFact) -> bool:
    if new.source not in ("statement", "fl401"):
        return False
    if fact_sources.partial_iso(old) == fact_sources.partial_iso(new.value) and fact_sources.partial_iso(new.value):
        return False
    return fact_sources.specificity(new.value) >= max(1, fact_sources.specificity(old))


_NON_NAME_RE = re.compile(r"^\W*(?:none|nil|n\s*/?\s*a|no|unknown|tbc|tba|not\s+(?:known|given|stated)|child|children|-+)\W*$", re.IGNORECASE)


def is_non_name(name: Any) -> bool:
    "A child row whose \"name\" is a word that stands for no name (``None``, ``N/A``, ``Unknown``): the record knows a child"
    return not str(name or "").strip() or bool(_NON_NAME_RE.match(str(name)))


def _is_placeholder_row(row: Mapping[str, Any]) -> bool:
    name = row.get("child_name")
    return intro_children.is_placeholder_child(name) or fact_sources.is_pr_name(name) or is_non_name(name)


def _children_fields(fact: SourceFact, row: Mapping[str, Any] | None = None) -> dict[str, Any]:
    first, middle, last = fact_sources.split_name(fact.value)
    fields: dict[str, Any] = {"name_first": first, "name_middle": middle, "name_last": last}
    if fact.dob and not (row or {}).get("dob_iso"):
        fields["dob_iso"] = fact.dob
    if fact.sex and not (row or {}).get("gender"):
        fields["gender"] = fact.sex
    return fields




def _parse_decisions(text: str) -> list[dict[str, Any]]:
    m = re.search(r"\[.*\]", text or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else []
    except ValueError:
        return []
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []


def _prompt(state: Mapping[str, Any], proposals: Sequence[SourceFact]) -> str:
    st = {
        "children": [{"row_id": c["child_id"], "name": c.get("child_name"), "dob": c.get("dob_iso") or "", "sex": c.get("gender") or "", "is_placeholder_or_pr": _is_placeholder_row(c)} for c in state["children"]],
        "dates": {k: v for k, v in state["dates"].items() if k in state["columns_present"]},
        "orders": state.get("orders", ""),
    }
    props = [
        {"n": i, "field": p.field, "value": p.value, "source": p.source, "evidence": p.evidence, "location": p.location, "dob": p.dob, "sex": p.sex, "as_iso": fact_sources.partial_iso(p.value) if p.field != "child" else ""}
        for i, p in enumerate(proposals)
    ]
    return PROMPT.format(state=json.dumps(st, ensure_ascii=False), proposals=json.dumps(props, ensure_ascii=False), dates=", ".join(DATE_COLUMNS), actions=", ".join(ACTIONS))




def reconcile(
    matter_id: str,
    *,
    sources: Mapping[str, fact_sources.Gathered | Sequence[SourceFact]],
    apply: bool = False,
    runner: Callable[[str], tuple[str, dict[str, Any]]],
    store: Any = None,
) -> dict[str, Any]:
    "Decide and (only with ``apply=True``) write. Returns ``{\"report\": counts and rule names only, \"changes\": the exact"
    store = store or ClientDbStore()
    state = store.state(str(matter_id))
    proposals: list[SourceFact] = []
    unverified = pr_source = 0
    for name in fact_sources.SOURCES:
        got = sources.get(name)
        if got is None:
            continue
        if isinstance(got, fact_sources.Gathered):
            proposals += got.facts
            unverified += got.unverified
            pr_source += got.pr_source_children
        else:
            proposals += list(got)
    findings: list[dict[str, Any]] = []
    rows = {c["child_id"]: c for c in state["children"]}
    for c in state["children"]:
        if fact_sources.is_pr_name(c.get("child_name")):
            findings.append({"rule": "pr_row", "field": "child", "row_id": c["child_id"]})
        elif is_non_name(c.get("child_name")):
            findings.append({"rule": "non_name_row", "field": "child", "row_id": c["child_id"]})
    for _ in range(pr_source):
        findings.append({"rule": "pr_source_child", "field": "child", "row_id": None})

    decisions: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []
    model_ok = True
    raw: list[dict[str, Any]] = []
    if proposals:
        try:
            text, _meta = runner(_prompt(state, proposals))
            raw = _parse_decisions(text)
            model_ok = bool(raw)
        except Exception:
            model_ok = False
    used_props: set[int] = set()
    used_rows: set[int] = set()

    def note(field: str, row_id: Any, action: str, rule: str, applied: bool = False) -> None:
        decisions.append({"field": field, "row_id": row_id, "action": action, "rule": rule, "applied": applied})

    for d in raw:
        fld = str(d.get("field") or "")
        action = str(d.get("action") or "").lower()
        if action not in ACTIONS or fld not in ("child", *DATE_COLUMNS):
            note(fld or "?", None, action or "?", "model_output_invalid")
            continue
        if action in ("keep", "leave"):
            note(fld, d.get("row_id"), action, "model_" + action)
            continue
        try:
            n = int(d.get("proposal"))
            prop = proposals[n] if 0 <= n < len(proposals) else None
        except (TypeError, ValueError):
            n, prop = -1, None
        if prop is None or prop.field != fld:
            note(fld, d.get("row_id"), action, "proposal_not_found")
            continue
        if n in used_props:
            note(fld, d.get("row_id"), action, "proposal_already_used")
            continue
        if fld in DATE_COLUMNS:
            _decide_date(state, fld, action, prop, n, changes, note, used_props)
        else:
            _decide_child(state, rows, d, action, prop, n, changes, note, used_props, used_rows)

    report = {
        "matter_id": str(matter_id),
        "children_in_record": len(state["children"]),
        "placeholders": sum(1 for c in state["children"] if intro_children.is_placeholder_child(c.get("child_name"))),
        "non_name_rows": sum(1 for f in findings if f["rule"] == "non_name_row"),
        "pr_rows": sum(1 for f in findings if f["rule"] == "pr_row"),
        "pr_source_children": pr_source,
        "proposals": len(proposals),
        "proposals_failed_verification": unverified,
        "model_ok": model_ok if proposals else None,
        "columns_missing": sorted(set(DATE_COLUMNS) - set(state["columns_present"])),
        "would_fill_children": sum(1 for c in changes if c["kind"] == "child_fill"),
        "would_replace_children": sum(1 for c in changes if c["kind"] == "child_replace"),
        "would_add_children": sum(1 for c in changes if c["kind"] == "child_add"),
        "would_write_dates": {f: sum(1 for c in changes if c["kind"] == "date" and c["field"] == f) for f in DATE_COLUMNS},
        "rules": _counts(x["rule"] for x in decisions),
        "applied": False,
    }
    result = {"report": report, "changes": changes, "decisions": decisions, "findings": findings}
    if apply:
        _apply(store, str(matter_id), changes, decisions)
        report["applied"] = True
        report["written"] = sum(1 for x in decisions if x["applied"])
        _log(str(matter_id), findings, decisions)
    return result


def _counts(items) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in items:
        out[i] = out.get(i, 0) + 1
    return out


def _decide_date(state, fld, action, prop, n, changes, note, used_props) -> None:
    if fld not in state["columns_present"]:
        note(fld, None, action, "column_missing")
        return
    old = str(state["dates"].get(fld) or "").strip()
    if action in ("fill", "add"):
        if old:
            note(fld, None, action, "date_already_set")
            return
        rule = "date_fill"
    else:
        if not old:
            rule = "date_fill"
        elif not date_replace_allowed(old, prop):
            note(fld, None, action, "date_replace_refused")
            return
        else:
            rule = "date_replace"
    used_props.add(n)
    changes.append({"kind": "date", "field": fld, "old": old, "new": prop.value, "source": prop.source, "evidence_id": prop.evidence_id, "rule": rule})
    note(fld, None, action, rule)


def _decide_child(state, rows, d, action, prop, n, changes, note, used_props, used_rows) -> None:
    if fact_sources.is_pr_name(prop.value):
        note("child", None, action, "pr_source_child")
        return
    named_keys = {intro_children.compact(c.get("child_name")) for c in state["children"] if not _is_placeholder_row(c)}
    if action == "add":
        if any(not _is_placeholder_row(c) and same_child(c, prop) for c in state["children"]) or intro_children.compact(prop.value) in named_keys:
            note("child", None, action, "add_refused_same_child")
        elif any(_is_placeholder_row(c) and c["child_id"] not in used_rows for c in state["children"]):
            note("child", None, action, "add_refused_placeholder_free")
        else:
            used_props.add(n)
            changes.append({"kind": "child_add", "field": "child", "row_id": None, "new": prop.value, "fields": _children_fields(prop), "source": prop.source, "evidence_id": prop.evidence_id, "rule": "child_add"})
            note("child", None, action, "child_add")
        return
    try:
        row_id = int(d.get("row_id"))
    except (TypeError, ValueError):
        note("child", None, action, "row_not_found")
        return
    row = rows.get(row_id)
    if row is None or row_id in used_rows:
        note("child", row_id, action, "row_not_found" if row is None else "row_already_used")
        return
    if row.get("dob_iso") and prop.dob and str(row["dob_iso"]) != prop.dob:
        note("child", row_id, action, "dob_conflict")
        return
    if _is_placeholder_row(row):
        if intro_children.compact(prop.value) in named_keys:
            note("child", row_id, action, "name_already_in_record")
            return
        rule, kind = ("pr_row_replaced" if fact_sources.is_pr_name(row.get("child_name")) else "placeholder_replaced"), "child_fill"
        fields = _children_fields(prop, row)
    else:
        if not same_child(row, prop):
            note("child", row_id, action, "not_the_same_child")
            return
        if not strictly_better_name(str(row.get("child_name") or ""), prop):
            note("child", row_id, action, "name_not_better")
            return
        rule, kind = "name_replaced", "child_replace"
        fields = _children_fields(prop, row)
        earlier = str(row.get("notes") or "").strip()
        fields["notes"] = (earlier + "; " if earlier else "") + f"Name was {row.get('child_name')} until the {prop.source} (ev:{prop.evidence_id})"
    used_props.add(n)
    used_rows.add(row_id)
    changes.append({"kind": kind, "field": "child", "row_id": row_id, "old": row.get("child_name"), "new": prop.value, "fields": fields, "source": prop.source, "evidence_id": prop.evidence_id, "rule": rule})
    note("child", row_id, action, rule)


def _apply(store, matter_id: str, changes, decisions) -> None:
    for c in changes:
        actor = f"fact_reconciler {c['source']} ev:{c['evidence_id']}"
        try:
            with _acting(actor):
                if c["kind"] in ("child_fill", "child_replace"):
                    store.update_child(c["row_id"], c["fields"])
                elif c["kind"] == "child_add":
                    store.add_child(matter_id, c["fields"])
                else:
                    store.update_field(matter_id, c["field"], c["new"])
            ok = True
        except Exception:
            ok = False
        for dec in decisions:
            if (dec["field"], dec.get("row_id"), dec["rule"]) == (c["field"], c.get("row_id"), c["rule"]) and not dec["applied"]:
                dec["applied"] = ok
                if not ok:
                    dec["rule"] = "write_failed"
                break


def _log(matter_id: str, findings, decisions) -> None:
    "One telemetry line per finding and per applied or refused decision: matter id, field, row id and rule. No values."
    try:
        from onboarding import field_audit

        for f in findings:
            field_audit.log_line({"matter": matter_id, "kind": "pr_audit", "field": f["field"], "row_id": f["row_id"], "rule": f["rule"], "by": "fact_reconciler"})
        for d in decisions:
            field_audit.log_line({"matter": matter_id, "kind": "fact_reconciler", "field": d["field"], "row_id": d.get("row_id"), "rule": d["rule"], "applied": d["applied"], "by": "fact_reconciler"})
    except Exception:
        pass


def anthropic_runner(model: str | None = None) -> Callable[[str], tuple[str, dict[str, Any]]]:
    def run(prompt: str) -> tuple[str, dict[str, Any]]:
        import model_backend

        import model_registry

        chosen = (model or model_backend.model_for_role(model_registry.ROLE_FACT_RECONCILER)).removeprefix("anthropic/")
        usage: dict[str, Any] = {}
        text = model_backend._run_anthropic(chosen, prompt, timeout=400, usage=usage, max_tokens=24000)
        return text, {"model": chosen, **(usage or {})}

    return run


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--matter", required=True)
    ap.add_argument("--statement", type=Path)
    ap.add_argument("--fl401", type=Path)
    ap.add_argument("--intro-text", type=Path, help="the intro's text (pdftotext output)")
    ap.add_argument("--apply", action="store_true", help="write (default: dry run, nothing written)")
    args = ap.parse_args(argv)
    sources: dict[str, Any] = {}
    runner = anthropic_runner()
    if args.intro_text:
        sources["intro"] = fact_sources.intro_facts(args.intro_text.read_text(encoding="utf-8"))
    if args.fl401:
        sources["fl401"] = fact_sources.fl401_facts(args.fl401)
    if args.statement:
        from docx import Document

        from documents import statement_reader
        from documents.statement_proofread import statement_paragraphs

        paras = statement_paragraphs(Document(str(args.statement)))
        claims, _meta = statement_reader.extract(paras, runner)
        verified, _drops = statement_reader.verify(claims, paras)
        sources["statement"] = fact_sources.statement_facts(verified, paras)
    out = reconcile(args.matter, sources=sources, apply=args.apply, runner=runner)
    print(json.dumps(out["report"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
