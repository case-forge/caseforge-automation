#!/usr/bin/env python3
"Weekly mail-classifier quality report, the alerts the supervisor shows, and the proposed-changes file."
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

_TOOLS = Path(__file__).resolve().parents[1]
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

from vergil import mail_qc

CONTROL_FLOOR = mail_qc._float_setting("CASEFORGE_MAIL_QC_CONTROL_FLOOR", 0.90)
CONTROL_MIN_N = mail_qc._int_setting("CASEFORGE_MAIL_QC_CONTROL_MIN_N", 30)
UNREVIEWED_DAYS = mail_qc._int_setting("CASEFORGE_MAIL_QC_UNREVIEWED_DAYS", 3)
DECIDE_BACKLOG_DAYS = mail_qc._int_setting("CASEFORGE_MAIL_QC_DECIDE_BACKLOG_DAYS", 7)
PROPOSAL_MIN_COUNT = mail_qc._int_setting("CASEFORGE_MAIL_QC_PROPOSAL_MIN_COUNT", 3)
BANDS = (("no model answer", None, None), ("below 0.50", 0.0, 0.5), ("0.50 to 0.75", 0.5, 0.75), ("0.75 to 0.90", 0.75, 0.9), ("0.90 and above", 0.9, 1.01))
OUT_NAME = "classifier-qc"



PolicyCells = list[dict[str, Any]]


def policy_cells() -> PolicyCells:
    "The classifier's override policy table, as cells the report can test against labels."
    try:
        from mail_intake import classifier

        provider: Callable[[], PolicyCells] | None = getattr(classifier, "override_policy_cells", None)
        return list(provider()) if provider else []
    except Exception:
        return []



def _rate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    agree = sum(1 for r in rows if r["verdict"] == "agree")
    interval = mail_qc.wilson(agree, n)
    return {
        "n": n,
        "agree": agree,
        "accuracy": round(agree / n, 4) if n else None,
        "ci95": [round(interval[0], 4), round(interval[1], 4)] if interval else None,
    }


def _band(conf: Any) -> str:
    if conf is None:
        return BANDS[0][0]
    for name, low, high in BANDS[1:]:
        if low <= float(conf) < high:
            return name
    return BANDS[-1][0]


def _scored(labels: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    "Latest labels that carry a computed agree/disagree verdict (the older sheet's lines do not)."
    return [r for r in labels.values() if r.get("verdict") in ("agree", "disagree")]


def _grouped(rows: list[dict[str, Any]], key: Callable[[dict[str, Any]], str]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[key(row)].append(row)
    return {name: _rate(group) for name, group in sorted(groups.items())}


def _side(row: dict[str, Any]) -> str:
    if row.get("route") == row.get("model_route"):
        return "model"
    if row.get("route") == row.get("rules_route"):
        return "rules"
    return "neither"


def disagreement_table(rows: list[dict[str, Any]], since: str | None = None) -> list[dict[str, Any]]:
    "Model route vs rules route, where they differ: whom the person sided with. Running (all labels)."
    cells: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {"n": 0, "model": 0, "rules": 0, "neither": 0, "new_this_week": 0})
    for row in rows:
        model, rules = row.get("model_route") or "", row.get("rules_route") or ""
        if not model or not rules or model == rules or not row.get("route"):
            continue
        cell = cells[(model, rules)]
        cell["n"] += 1
        cell[_side(row)] += 1
        if since and str(row.get("saved_utc") or "") >= since:
            cell["new_this_week"] += 1
    return [{"model_route": m, "rules_route": r, **v} for (m, r), v in sorted(cells.items(), key=lambda kv: (-kv[1]["n"], kv[0]))]


def policy_evidence(rows: list[dict[str, Any]], cells: PolicyCells) -> list[dict[str, Any]]:
    out = []
    for cell in cells:
        route, floor, applies = str(cell.get("model_route") or ""), float(cell.get("min_model_conf") or 0), cell.get("applies")
        review_cell = "rules said review" in str(cell.get("cell") or "").lower()
        assigned_cell = "rules assigned" in str(cell.get("cell") or "").lower()

        def in_situation(r: dict[str, Any]) -> bool:
            if not (review_cell or assigned_cell):
                return True
            return mail_qc.is_undecided(str(r.get("rules_route") or "")) == review_cell

        hit = [r for r in rows if r.get("model_route") == route and (r.get("model_conf") or 0) >= floor and r.get("rules_route") and r.get("rules_route") != route and r.get("route") and in_situation(r)]
        support = sum(1 for r in hit if _side(r) == applies)
        contradict = sum(1 for r in hit if _side(r) in ("model", "rules") and _side(r) != applies)
        out.append({"cell": cell.get("cell") or route, "model_route": route, "min_model_conf": floor, "applies": applies, "n": len(hit), "supports": support, "contradicts": contradict, "neither": len(hit) - support - contradict})
    return out


def proposed_changes(rows: list[dict[str, Any]], min_count: int = PROPOSAL_MIN_COUNT) -> list[dict[str, Any]]:
    "Repeated corrections of one shape: (route_source, classifier route, right route), count >= ``min_count``."
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row.get("verdict") == "disagree" and row.get("route"):
            groups[(str(row.get("route_source") or ""), str(row.get("applied_route") or ""), str(row["route"]))].append(row)
    out = []
    for (source, applied, right), members in groups.items():
        if len(members) < min_count:
            continue
        confs = [m["model_conf"] for m in members if m.get("model_conf") is not None]
        out.append({
            "route_source": source or "(none recorded)",
            "classifier_route": applied,
            "right_route": right,
            "count": len(members),
            "model_was_right": sum(1 for m in members if m.get("model_route") == right),
            "rules_were_right": sum(1 for m in members if m.get("rules_route") == right),
            "model_conf_range": [round(min(confs), 2), round(max(confs), 2)] if confs else None,
            "job_ids": sorted(m["job_id"] for m in members)[:20],
        })
    return sorted(out, key=lambda p: (-p["count"], p["route_source"], p["classifier_route"], p["right_route"]))



def compute(directory: Path | None = None, *, now: dt.datetime | None = None, cells: PolicyCells | None = None) -> dict[str, Any]:
    moment = now or mail_qc._now()
    labels = mail_qc.latest_labels(directory)
    rows = _scored(labels)
    week_ago = mail_qc._iso(moment - dt.timedelta(days=7))
    by_pool = {pool: [r for r in rows if r.get("pool") == pool] for pool in (mail_qc.POOL_CONTROL, mail_qc.POOL_REVIEW, mail_qc.POOL_DECIDE)}
    report: dict[str, Any] = {
        "generated_utc": mail_qc._iso(moment),
        "gold_labels": sum(1 for r in labels.values() if r.get("route")),
        "scored": len(rows),
        "pools": {pool: _rate(group) for pool, group in by_pool.items()},
        "by_pool": {},
        "disagreements": disagreement_table(rows, week_ago),
        "proposed_changes": proposed_changes(rows),
    }
    for pool, group in by_pool.items():
        report["by_pool"][pool] = {
            "per_route": _grouped(group, lambda r: str(r.get("applied_route") or "(none)")),
            "per_route_source": _grouped(group, lambda r: str(r.get("route_source") or "(none recorded)")),
            "per_confidence_band": _grouped(group, lambda r: _band(r.get("model_conf"))),
        }
    table = policy_cells() if cells is None else cells
    report["policy"] = {"present": bool(table), "cells": policy_evidence(rows, table)}
    report["resolutions_recorded"] = sum(1 for r in labels.values() if r.get("pool") == mail_qc.POOL_DECIDE and r.get("route"))
    return report


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.0f}%"


def _line(name: str, rate: dict[str, Any]) -> str:
    ci = rate["ci95"]
    span = f" (95% {_pct(ci[0])} to {_pct(ci[1])})" if ci else ""
    return f"- {name}: {rate['agree']} of {rate['n']} agreed, {_pct(rate['accuracy'])}{span}"


def render_markdown(report: dict[str, Any]) -> str:
    out = [f"# Mail classifier quality, week to {report['generated_utc'][:10]}", "",
           f"Gold labels: {report['gold_labels']}. Scored (agree or disagree recorded): {report['scored']}.",
           f"Routes chosen by people on the decision tab and recorded (not applied by the pipeline): {report['resolutions_recorded']}.", ""]
    names = {mail_qc.POOL_CONTROL: "Control pool (confident applied routes)", mail_qc.POOL_REVIEW: "Needs-review pool", mail_qc.POOL_DECIDE: "Decision tab (blocked emails a person routed)"}
    for pool, title in names.items():
        out += [f"## {title}", _line("Overall", report["pools"][pool])]
        detail = report["by_pool"][pool]
        for heading, key in (("Per route", "per_route"), ("Per route source", "per_route_source"), ("Per model confidence band", "per_confidence_band")):
            if detail[key]:
                out += ["", f"{heading}:"] + [_line(n, r) for n, r in detail[key].items()]
        out.append("")
    out += ["## Model against rules, where they differed (running)", ""]
    if report["disagreements"]:
        out += ["| Model said | Rules said | Cases | Person chose model | rules | neither | New this week |", "|---|---|---|---|---|---|---|"]
        out += [f"| {d['model_route']} | {d['rules_route']} | {d['n']} | {d['model']} | {d['rules']} | {d['neither']} | {d['new_this_week']} |" for d in report["disagreements"]]
    else:
        out.append("No labelled case yet where the model and the rules differed.")
    out += ["", "## Override policy table", ""]
    if not report["policy"]["present"]:
        out.append("The classifier's policy table could not be read (`override_policy_cells()` in `mail_intake.classifier`); nothing to test.")
    else:
        out += ["| Cell | Model route | From confidence | Applies | Cases | Supported | Contradicted | Neither |", "|---|---|---|---|---|---|---|---|"]
        out += [f"| {c['cell']} | {c['model_route']} | {c['min_model_conf']} | {c['applies']} | {c['n']} | {c['supports']} | {c['contradicts']} | {c['neither']} |" for c in report["policy"]["cells"]]
    out += ["", f"Proposed changes: {len(report['proposed_changes'])} pattern(s); see proposed-changes.md.", ""]
    return "\n".join(out)


def render_proposals(report: dict[str, Any]) -> str:
    out = ["# Proposed classifier changes", "",
           f"Generated {report['generated_utc']}. Patterns where people corrected the classifier the same way {PROPOSAL_MIN_COUNT} or more times.",
           "Descriptors only: no email text, subject or name. Look the cases up by job id through the hub if you need them.",
           "Nothing here has been applied; an engineer turns a pattern into a rule or prompt change, with a test.", ""]
    if not report["proposed_changes"]:
        out.append("No repeated correction yet.")
    for p in report["proposed_changes"]:
        conf = f"model confidence {p['model_conf_range'][0]} to {p['model_conf_range'][1]}" if p["model_conf_range"] else "no model answer"
        out += [f"## {p['classifier_route']} should be {p['right_route']} (route source: {p['route_source']})", "",
                f"- Corrected {p['count']} times; {conf}.",
                f"- The model had the right route in {p['model_was_right']}; the rules had it in {p['rules_were_right']}.",
                f"- Job ids: {', '.join(p['job_ids'])}", ""]
    return "\n".join(out)



def _qc_activity(labels: dict[str, dict[str, Any]]) -> dt.datetime | None:
    moments = [mail_qc.parse_moment(r.get("saved_utc")) for r in labels.values() if r.get("pool") in (mail_qc.POOL_REVIEW, mail_qc.POOL_CONTROL)]
    moments = [m for m in moments if m]
    return max(moments) if moments else None


def alerts(directory: Path | None = None, *, now: dt.datetime | None = None, db_path: Path | None = None, generate: bool = False) -> list[dict[str, Any]]:
    "Plain alert dicts (key, severity, title, summary, next_action). Counts only; never a name or a subject."
    moment = now or mail_qc._now()
    folder = directory or mail_qc.data_dir()
    found: list[dict[str, Any]] = []
    labels = mail_qc.latest_labels(folder)
    rows = _scored(labels)

    control = _rate([r for r in rows if r.get("pool") == mail_qc.POOL_CONTROL])
    if control["n"] >= CONTROL_MIN_N and control["accuracy"] is not None and control["accuracy"] < CONTROL_FLOOR:
        found.append({
            "key": "mail-intake:classifier-qc-control-accuracy", "severity": "amber",
            "title": "Mail classifier: accuracy on confident routes is below the floor",
            "summary": f"{control['agree']} of {control['n']} control items agreed ({_pct(control['accuracy'])}); the floor is {_pct(CONTROL_FLOOR)} once {CONTROL_MIN_N} are in.",
            "next_action": "Read the weekly report's proposed changes; confident routes are being corrected more often than expected.",
        })

    if mail_qc.qc_dir(folder).exists():
        try:
            today = moment.date().isoformat()
            payload = mail_qc.ensure_day(today, directory=folder, db_path=db_path) if generate else None
            if payload is None and mail_qc.day_path(today, folder).exists():
                payload = json.loads(mail_qc.day_path(today, folder).read_text(encoding="utf-8"))
            files = sorted(p.stem for p in mail_qc.qc_dir(folder).glob("????-??-??.json"))
            if payload and files:
                open_items = sum(1 for it in payload["items"] if it["job_id"] not in labels)
                last = _qc_activity(labels) or mail_qc.parse_moment(files[0] + "T00:00:00Z")
                idle = (moment - last).days if last else 0
                if open_items and idle > UNREVIEWED_DAYS:
                    found.append({
                        "key": "mail-intake:classifier-qc-control-unreviewed", "severity": "amber",
                        "title": "Mail classifier Control has been left for more than 3 days",
                        "summary": f"{open_items} of today's {len(payload['items'])} Control item(s) are unreviewed; the last answer was {idle} days ago.",
                        "next_action": "Open Improve mail classifier, Control, and do today's batch.",
                    })
        except Exception:
            pass

    try:
        view = mail_qc.decide_view(0, directory=folder, db_path=db_path, now=moment)
        if view["total"] and view["oldest_days"] > DECIDE_BACKLOG_DAYS:
            found.append({
                "key": "mail-intake:classifier-qc-decide-backlog", "severity": "amber",
                "title": "Mail classifier: emails have waited too long for a route decision",
                "summary": f"{view['total']} email(s) wait on the Review tab; the oldest has waited {view['oldest_days']:.0f} days (limit {DECIDE_BACKLOG_DAYS}).",
                "next_action": "Open Improve mail classifier, Review.",
            })
    except Exception:
        pass

    try:
        from mail_intake import human_decision

        chosen = human_decision.qc_alert(db_path=db_path)
        if chosen is not None:
            found.append(chosen)
    except Exception:
        pass
    return found



def _out_dir() -> Path:
    override = os.environ.get("CASEFORGE_MAIL_QC_REPORT_DIR", "").strip()
    if override:
        return Path(override)
    try:
        from telemetry_sqlite import resolve_telemetry_root

        return Path(resolve_telemetry_root()) / OUT_NAME
    except Exception:
        return Path(__file__).resolve().parents[2] / "telemetry" / OUT_NAME


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--labels-dir", type=Path, default=None, help="folder holding labels.jsonl (default: CASEFORGE_MAIL_REVIEW_DIR)")
    parser.add_argument("--out-dir", type=Path, default=None, help="where to write the report (default: telemetry/classifier-qc)")
    args = parser.parse_args(argv)
    report = compute(args.labels_dir)
    out = args.out_dir or _out_dir()
    out.mkdir(parents=True, exist_ok=True)
    stamp = report["generated_utc"][:10]
    (out / f"weekly-{stamp}.md").write_text(render_markdown(report), encoding="utf-8")
    (out / "weekly-latest.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    (out / "proposed-changes.md").write_text(render_proposals(report), encoding="utf-8")
    print(f"classifier-qc: {report['gold_labels']} gold label(s), {report['scored']} scored, {len(report['proposed_changes'])} proposed change(s), report in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
