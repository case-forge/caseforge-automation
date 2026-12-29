#!/usr/bin/env python3
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools"))

import ops_db


def summarise_ambiguous(states: Iterable[dict[str, Any]]) -> dict[str, Any]:
    by_domain_route: collections.Counter = collections.Counter()
    set_counts: collections.Counter = collections.Counter()
    set_labels: dict[frozenset, set] = collections.defaultdict(set)
    total = 0
    for state in states:
        total += 1
        msg = state.get("message") or {}
        det = state.get("deterministic") or {}
        domain = str(msg.get("sender_domain") or "") or "(unknown)"
        route = str(det.get("route") or "") or "(none)"
        by_domain_route[(domain, route)] += 1

        candidates = (state.get("ai_matter") or {}).get("candidate_audit") or []
        ids = [str(c.get("matter_id")) for c in candidates if c.get("matter_id")]
        if len(set(ids)) >= 2:
            key = frozenset(ids)
            set_counts[key] += 1
            for c in candidates:
                label = str(c.get("root_label") or "").strip()
                if label:
                    set_labels[key].add(label)

    domain_rows = [
        {"sender_domain": d, "route": r, "count": n}
        for (d, r), n in by_domain_route.most_common()
    ]
    set_rows = [
        {
            "matter_ids": sorted(key),
            "count": n,
            "root_labels": sorted(set_labels.get(key, set())),
        }
        for key, n in set_counts.most_common()
    ]
    return {"total": total, "by_domain_route": domain_rows, "candidate_sets": set_rows}


def _load_ambiguous_states(conn) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT state_json FROM agent_jobs
        WHERE job_type='mail-intake' AND status='blocked'
          AND blocker_text LIKE 'matter_ambiguous%'
        """
    ).fetchall()
    states = []
    for (sj,) in rows:
        try:
            states.append(json.loads(sj or "{}"))
        except (TypeError, ValueError):
            continue
    return states


def _render(report: dict[str, Any], top: int) -> str:
    lines = [
        f"# matter_ambiguous report — {report['total']} blocked emails",
        "",
        "Live re-route is owner-gated (G8). This is decision support only.",
        "",
        f"## Top {top} sender-domain × deterministic-route (where ambiguity concentrates)",
    ]
    for row in report["by_domain_route"][:top]:
        lines.append(f"  {row['count']:5}  {row['route']:<22} {row['sender_domain']}")
    lines += ["", f"## Explicit candidate tiebreak sets ({len(report['candidate_sets'])})"]
    if not report["candidate_sets"]:
        lines.append("  (none recorded — AI matter pass did not run on these rows)")
    for row in report["candidate_sets"][:top]:
        labels = ", ".join(row["root_labels"]) or "—"
        lines.append(f"  {row['count']:5}  matters {', '.join(row['matter_ids'])}  [{labels}]")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only matter_ambiguous owner report")
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--json", action="store_true", help="Print JSON instead of text")
    ap.add_argument("--out", default="", help="Optional report path (default artifacts/)")
    args = ap.parse_args(argv)

    with ops_db.connect() as conn:
        report = summarise_ambiguous(_load_ambiguous_states(conn))

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        text = _render(report, args.top)
        print(text)
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
        out = Path(args.out) if args.out else REPO_ROOT / "artifacts" / f"matter-ambiguous-report-{stamp}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"(written to {out})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
