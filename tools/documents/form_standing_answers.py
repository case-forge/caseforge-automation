#!/usr/bin/env python3
"The firm's standing answers on the court's own blank forms."
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import firm_pack
import firm_profile
from documents import order_registry

BLANK_FORMS: dict[str, Path] = {form: rec["path"] for form, rec in order_registry.forms().items()}

SOURCES: dict[str, tuple[str, str]] = {
    "fl401": ("02/23", "https://www.gov.uk/government/publications/apply-for-a-non-molestation-or-occupation-order-fl401"),
    "c100": ("06/26", "https://www.gov.uk/government/publications/form-c100-application-under-the-children-act-1989-for-a-child-arrangements-prohibited-steps-specific-issue-section-8-order-or-to-vary-or-discharge"),
    "c1a": ("06/26", "https://www.gov.uk/government/publications/form-c1a-provide-supplemental-information-when-making-or-responding-to-allegations-of-harm-and-domestic-violence"),
    "c2": ("06/26", "https://www.gov.uk/government/publications/make-an-application-in-existing-court-proceedings-relating-to-children-form-c2"),
    "c8": ("06/26", "https://www.gov.uk/government/publications/apply-to-keep-your-contact-details-confidential-form-c8"),
    "fp2": ("11/14", "https://www.gov.uk/government/publications/form-fp2-application-notice-part-18-of-the-family-procedure-rules-2010"),
}


def postcode_parts(postcode: str) -> tuple[str, str]:
    "``ZZ999ZZ`` or ``ZZ99 9ZZ`` as ``(\"ZZ99\", \"9ZZ\")``: the inward code is always the last three characters."
    squeezed = "".join(str(postcode or "").split()).upper()
    return (squeezed[:-3], squeezed[-3:]) if len(squeezed) > 3 else (squeezed, "")


def _spaced_postcode(profile: firm_profile.FirmProfile) -> str:
    outward, inward = postcode_parts(profile.legal_rep_postcode)
    return f"{outward} {inward}".strip()


def _address_lines(profile: firm_profile.FirmProfile, *, postcode: bool = False) -> str:
    lines = [profile.legal_rep_address_building, profile.legal_rep_address_line2, profile.legal_rep_address_town, profile.legal_rep_address_county]
    if postcode:
        lines.append(_spaced_postcode(profile))
    return "\n".join(line for line in lines if line)


def _c100(p: firm_profile.FirmProfile) -> dict[str, Any]:
    return {
        "Check Box 2027": True,
        "Text Field 247": p.legal_rep_name,
        "Text Field 248": p.legal_rep_firm,
        "Text Field 1039": p.legal_rep_address_building,
        "Text Field 1037": p.legal_rep_address_town,
        "Text Field 1035": p.legal_rep_postcode,
        "Text Field 131": p.legal_rep_phone,
        "Text Field 251": p.pba_number,
        "Text Field 252": p.legal_rep_email,
        "Check Box 237": True,
        "Check Box 239": True,
        "Text Field 255": p.statement_of_truth_signer,
        "Text Field 256": p.statement_of_truth_firm,
        "Text Field 257": p.statement_of_truth_position,
    }


def _c1a(p: firm_profile.FirmProfile) -> dict[str, Any]:
    outward, inward = postcode_parts(p.legal_rep_postcode)
    return {
        "Solicitor acting for you - yes": True,
        "Your solicitor's name": p.legal_rep_name,
        "Your solicitor's firm's name": p.legal_rep_firm,
        "Your solicitor's address": _address_lines(p),
        "Your solicitor's postcode - 1": outward,
        "Your solicitor's postcode - 2": inward,
        "Your solicitor's telephone number": p.legal_rep_phone,
        "Your solicitor's email address": p.legal_rep_email,
        "Text12": p.statement_of_truth_signer,
        "Text13": p.statement_of_truth_firm,
        "Text14": p.statement_of_truth_position,
    }


def _c2(p: firm_profile.FirmProfile) -> dict[str, Any]:
    outward, inward = postcode_parts(p.legal_rep_postcode)
    return {
        "5. Solicitor acting - yes": True,
        "Solicitor's name": p.legal_rep_name,
        "Name of firm": p.legal_rep_firm,
        "Solicitor's address": _address_lines(p),
        "Solicitor's address - postcode 1": outward,
        "Solicitor's address - postcode 2": inward,
        "Solicitor's phone number": p.legal_rep_phone,
        "Your solicitor's fee account number": p.pba_number,
        "Your solicitor's email address": p.legal_rep_email,
        "Check Box 4": True,
        "Check Box 2": True,
        "Text Field 9": p.statement_of_truth_signer,
        "Text Field 8": p.statement_of_truth_firm,
        "Text Field 7": p.statement_of_truth_position,
    }


def _c8(p: firm_profile.FirmProfile) -> dict[str, Any]:
    return {
        "Check Box 26": True,
        "Check Box 23": True,
        "Text Field 89": p.statement_of_truth_signer,
        "Text Field 88": p.statement_of_truth_firm,
        "Text Field 87": p.statement_of_truth_position,
    }


def _fp2(p: firm_profile.FirmProfile) -> dict[str, Any]:
    return {
        "Name of solicitor": p.legal_rep_name,
        "Name of firm": p.legal_rep_firm,
        "Solicitor's Address": _address_lines(p, postcode=True),
        "Solicitor's telephone number": p.legal_rep_phone,
        "Solicitor's email address": p.legal_rep_email,
        "Solicitor's fee account number": p.pba_number,
        "SOT First applicant full name": p.statement_of_truth_signer,
    }


def _fl401(p: firm_profile.FirmProfile) -> dict[str, Any]:
    from documents import fill_fl401_pdf

    return {**fill_fl401_pdf.HOUSE_TEXT, **fill_fl401_pdf.firm_fields(p)}


_BUILDERS: dict[str, Callable[[firm_profile.FirmProfile], dict[str, Any]]] = {
    "fl401": _fl401, "c100": _c100, "c1a": _c1a, "c2": _c2, "c8": _c8, "fp2": _fp2,
}
FORMS = tuple(_BUILDERS)


def standing_answers(form: str, profile: firm_profile.FirmProfile | None = None) -> dict[str, Any]:
    "The firm's answers on ``form``: field name to text, or True for a tick. Empty values are left out."
    if form not in _BUILDERS:
        raise KeyError(f"no standing answers for form {form!r}; known: {', '.join(FORMS)}")
    values = {**_BUILDERS[form](profile or firm_profile.load_profile()), **firm_pack.profile_json("form-answers")["standing"].get(form, {})}
    return {name: value for name, value in values.items() if value is True or str(value or "").strip()}


def fill_blank(form: str, output: Path, *, facts: dict[str, Any] | None = None, profile: firm_profile.FirmProfile | None = None,
               blank: Path | None = None, sign: bool = True) -> dict[str, Any]:
    "The court's blank ``form`` with the firm's standing answers (and any ``facts``, by field name, which win) and the"
    from documents import sot_signature
    from documents.pdf_acroform_fill import fill_acroform

    values = {**standing_answers(form, profile), **(facts or {})}
    result = fill_acroform(template=blank or BLANK_FORMS[form], output=output, facts=values)
    result["signature"] = sot_signature.sign_file(output, form) if sign and form in sot_signature.FORMS else None
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("form", choices=FORMS)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--no-signature", action="store_true")
    args = parser.parse_args(argv)
    print(json.dumps(fill_blank(args.form, args.output, sign=not args.no_signature), indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
