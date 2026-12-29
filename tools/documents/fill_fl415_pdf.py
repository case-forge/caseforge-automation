"FL415 Statement of service (04.26) filler."
import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import firm_profile
import london_time
from documents.pdf_acroform_fill import fill_acroform
import firm_pack

TEMPLATE = firm_pack.path("templates", "PDF Templates", "FL415 Statement of Service 0426.pdf")
NAME_PLACEHOLDER = "[insert name here]"
HOW_PLACEHOLDER = "[insert date, time and means of service here]"

CASE_NUMBER = "Mobile number  14"
APPLICANT = "Mobile number  18"
RESPONDENT = "Mobile number  17"
COURT = "Address County (optional) 15"
TABLE_PERSON, TABLE_HOW, TABLE_FORMS = "Text1", "Text2", "Text3"
BELIEVES_APPLICANT = "Check Box 25"
SERVED_BY_LEGAL_REP = "Reasons for referring Service User 82"
SIGNER, FIRM, POSITION = "Text Field 59", "Text Field 58", "Text Field 57"
SIGNED_DATE = "Text Field 108"


def build_facts(facts: dict, profile: firm_profile.FirmProfile | None = None) -> dict:
    profile = profile or firm_profile.load_profile()
    rows = facts.get("served") or []
    return {
        CASE_NUMBER: facts.get("case_number", ""),
        APPLICANT: facts.get("applicant", ""),
        RESPONDENT: facts.get("respondent", ""),
        COURT: facts.get("court", ""),
        TABLE_PERSON: "\n\n".join(str(r.get("person", "")) for r in rows),
        TABLE_HOW: "\n\n".join(str(r.get("how") or HOW_PLACEHOLDER) for r in rows),
        TABLE_FORMS: "\n\n".join(str(r.get("forms", "")) for r in rows),
        BELIEVES_APPLICANT: True,
        SERVED_BY_LEGAL_REP: True,
        SIGNER: NAME_PLACEHOLDER,
        SIGNED_DATE: str(facts.get("signed_date") or "").strip() or london_time.london_today().strftime("%d%m%Y"),
        FIRM: profile.statement_of_truth_firm,
        POSITION: profile.statement_of_truth_position,
    }


def fill_fl415(*, output: Path, facts: dict, template: Path = TEMPLATE, profile: firm_profile.FirmProfile | None = None) -> dict:
    return fill_acroform(template=template, output=output, facts=build_facts(facts, profile))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--facts-json", required=True, help="Path to the facts JSON file")
    parser.add_argument("--output", required=True, help="Output PDF path")
    parser.add_argument("--template", default=str(TEMPLATE), help="Template PDF (default: the official FL415 04.26)")
    args = parser.parse_args()
    facts = json.loads(Path(args.facts_json).read_text(encoding="utf-8"))
    report = fill_fl415(output=Path(args.output), facts=facts, template=Path(args.template))
    print(json.dumps(report, indent=2))
    return 1 if report["missing_fields"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
