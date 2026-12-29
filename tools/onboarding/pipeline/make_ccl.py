#!/usr/bin/env python3
"Make one client care letter through Caseflow's ``ccl`` step, from the command line."
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from onboarding import pipeline
from onboarding.pipeline import step_ccl, step_ref


def check(*, matter_id: str) -> dict[str, Any]:
    "The ``ccl`` step's verdict for one client, without making anything."
    return step_ccl.status(pipeline.load_context(matter_id))


def make(*, by: str, matter_id: str, force: bool = False, address_checked: bool = False) -> dict[str, Any]:
    "Run the client care letter step for one client and log it. Returns ``{ok, message}``."
    by = str(by or "").strip()
    if not by:
        raise pipeline.PipelineError("say who is asking (--by)")
    if force and address_checked:
        raise pipeline.PipelineError("--force and --address-checked are separate runs, as on the button")
    variant = step_ccl.FORCE if force else step_ccl.ADDRESS_CHECKED if address_checked else ""
    out = pipeline.run_step(str(matter_id), "ccl", by, variant=variant, mode="manual")
    return {"ok": out["ok"], "message": out["message"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--matter-id", required=True, help="The client's matter number (what the Case Flow tab uses)")
    parser.add_argument("--by", default="", help="Who asked for the letter; written to the activity log")
    parser.add_argument("--check", action="store_true", help=f"Say what {step_ref('ccl')} would do; make nothing")
    parser.add_argument("--force", action="store_true", help="Make it anyway: skip only the 7-day referral-age check")
    parser.add_argument(
        "--address-checked",
        action="store_true",
        help="A person has checked the referral's email address is the client's, though it does not carry their name",
    )
    args = parser.parse_args(argv)

    if args.check:
        verdict = check(matter_id=args.matter_id)
        print(json.dumps({k: verdict.get(k) for k in ("status", "code", "summary", "detail", "can_run")}, indent=2))
        return 0
    try:
        out = make(by=args.by, matter_id=args.matter_id, force=args.force, address_checked=args.address_checked)
    except pipeline.PipelineError as exc:
        print(json.dumps({"ok": False, "message": str(exc)}, indent=2))
        return 2
    print(json.dumps(out, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
