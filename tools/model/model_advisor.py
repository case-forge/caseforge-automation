#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools"))



SHORT_PROMPT_CHARS = 600
LARGE_SHARE_AMBER = 0.70

MODEL_SMALL_KEYWORDS = (
    "classify", "extract", "route", "lookup", "look up", "check status",
    "find matter", "match", "normalise", "normalize", "format", "summarise field",
    "subject line", "detect newsletter", "parse date", "parse name",
)

MODEL_LARGE_KEYWORDS = (
    "draft", "write a letter", "attendance note", "client care",
    "counsel brief", "position statement", "bundle", "legal analysis",
    "interpret order", "witness statement", "onboard",
)



def probe_llamacpp(timeout: int = 4) -> dict[str, Any]:
    try:
        import model_backend

        result = model_backend.probe_llamacpp_backend(timeout=timeout)
        return {"reachable": bool(result.get("reachable")), "detail": str(result)}
    except Exception as exc:
        return {"reachable": False, "detail": str(exc)}



def classify_task(description: str) -> dict[str, str]:
    lowered = description.lower()
    for kw in MODEL_LARGE_KEYWORDS:
        if kw in lowered:
            return {"tier": "large", "reason": f"keyword '{kw}' → drafting/legal output"}
    for kw in MODEL_SMALL_KEYWORDS:
        if kw in lowered:
            return {"tier": "small", "reason": f"keyword '{kw}' → structured extraction/routing"}
    return {"tier": "unknown", "reason": "no decisive keyword found; default to MODEL_LARGE for safety"}



def _query_events(days: int) -> list[dict[str, Any]]:
    try:
        from telemetry_sqlite import connect_telemetry

        conn = connect_telemetry()
        cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat()
        cur = conn.execute(
            """
            SELECT provider, selected_model, route_label, prompt_chars,
                   input_tokens, output_tokens, estimated_cost_usd, elapsed_seconds
            FROM model_context_events
            WHERE recorded_at >= ?
            ORDER BY recorded_at DESC
            """,
            (cutoff,),
        )
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception:
        return []


def analyse(days: int = 7) -> dict[str, Any]:
    events = _query_events(days)
    if not events:
        return {"days": days, "total_events": 0, "message": "No model_context_events found."}

    total = len(events)
    by_tier: dict[str, int] = {}
    by_provider: dict[str, int] = {}
    large_short_prompt: list[dict[str, Any]] = []

    for ev in events:
        route = str(ev.get("route_label") or "")
        provider = str(ev.get("provider") or "none")
        if "small" in route:
            tier = "small"
        elif "large" in route or "big" in route or "heavy" in route:
            tier = "large"
        else:
            tier = "deterministic"
        by_tier[tier] = by_tier.get(tier, 0) + 1
        by_provider[provider] = by_provider.get(provider, 0) + 1

        if tier == "large" and provider not in ("none", ""):
            chars = int(ev.get("prompt_chars") or 0)
            if 0 < chars < SHORT_PROMPT_CHARS:
                large_short_prompt.append(
                    {
                        "model": str(ev.get("selected_model") or "?"),
                        "provider": provider,
                        "prompt_chars": chars,
                        "elapsed_s": ev.get("elapsed_seconds"),
                    }
                )

    model_calls = total - by_tier.get("deterministic", 0)
    large_calls = by_tier.get("large", 0)
    small_calls = by_tier.get("small", 0)
    large_share = round(large_calls / model_calls, 2) if model_calls else 0.0

    llamacpp_calls = by_provider.get("llamacpp", 0)
    llamacpp_share = round(llamacpp_calls / model_calls, 2) if model_calls else 0.0

    advisories: list[str] = []
    if large_share > LARGE_SHARE_AMBER and model_calls >= 5:
        advisories.append(
            f"MODEL_LARGE is {int(large_share * 100)}% of model calls — review whether "
            "any are extracting/routing work that MODEL_SMALL handles."
        )
    if large_short_prompt:
        advisories.append(
            f"{len(large_short_prompt)} MODEL_LARGE call(s) had prompt < {SHORT_PROMPT_CHARS} chars "
            "— these are strong candidates for MODEL_SMALL."
        )
    if llamacpp_calls == 0 and model_calls > 0:
        advisories.append(
            "No llama.cpp calls in this window. Run `--probe-llamacpp` to check if the free "
            "local backend is available for MODEL_SMALL tasks."
        )

    return {
        "days": days,
        "total_events": total,
        "model_calls": model_calls,
        "by_tier": by_tier,
        "by_provider": by_provider,
        "large_share": large_share,
        "llamacpp_share": llamacpp_share,
        "large_short_prompt_candidates": len(large_short_prompt),
        "large_short_prompt_examples": large_short_prompt[:3],
        "advisories": advisories,
    }



def _render(report: dict[str, Any]) -> str:
    lines = [
        f"# Model advisor — last {report['days']} days",
        f"  total events: {report['total_events']}  model calls: {report.get('model_calls', 0)}",
        f"  by tier:     {report.get('by_tier', {})}",
        f"  by provider: {report.get('by_provider', {})}",
        f"  MODEL_LARGE share: {int((report.get('large_share', 0)) * 100)}%"
        f"  |  llama.cpp share: {int((report.get('llamacpp_share', 0)) * 100)}%",
        f"  MODEL_LARGE short-prompt candidates: {report.get('large_short_prompt_candidates', 0)}",
    ]
    advisories = report.get("advisories", [])
    if advisories:
        lines.append("\nAdvisories:")
        for a in advisories:
            lines.append(f"  ⚠  {a}")
    else:
        lines.append("\n✅  No model efficiency advisories.")
    examples = report.get("large_short_prompt_examples", [])
    if examples:
        lines.append("\nShort-prompt MODEL_LARGE examples (top 3):")
        for ex in examples:
            lines.append(f"  [{ex['provider']}/{ex['model']}] {ex['prompt_chars']} chars, {ex.get('elapsed_s', '?')}s")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Model efficiency advisor for CaseForge Automation.")
    ap.add_argument("--days", type=int, default=7, help="Analysis window in days (default: 7).")
    ap.add_argument("--json", action="store_true", help="Emit JSON output.")
    ap.add_argument("--probe-llamacpp", action="store_true", help="Check whether the local llama.cpp backend is reachable.")
    ap.add_argument(
        "--classify",
        metavar="TASK",
        help="Classify a task description into the recommended model tier (deterministic, no model call).",
    )
    args = ap.parse_args(argv)

    if args.probe_llamacpp:
        result = probe_llamacpp()
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            status = "reachable ✅" if result["reachable"] else "not reachable ❌"
            print(f"llama.cpp: {status}  ({result['detail']})")
        return 0 if result["reachable"] else 1

    if args.classify:
        result = classify_task(args.classify)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            tier = result["tier"].upper()
            print(f"Tier: {tier}  |  {result['reason']}")
            if tier == "SMALL":
                print("Suggestion: run on a small-tier role (llama.cpp if available).")
            elif tier == "LARGE":
                print("Suggestion: a large-tier role is required.")
            else:
                print("Suggestion: default to MODEL_LARGE; refine description for a sharper classification.")
        return 0

    report = analyse(args.days)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(_render(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
