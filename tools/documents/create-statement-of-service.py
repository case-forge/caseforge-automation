#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from docx import Document
from pypdf import PdfReader, PdfWriter

_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import firm_profile
from documents.court_heading import FAMILY_LAW_ACT_LINE, court_line, matter_lines
from documents.family_court_names import COURT_TO_CONFIRM, printable_court
from documents import doc_properties

_PROFILE = firm_profile.load_profile()
DEFAULT_SIGNER_ROLE = f"{_PROFILE.firm_name} {_PROFILE.office_street}"
DEFAULT_SIGNER_OFFICE = (
    f"{_PROFILE.office_town} {_PROFILE.office_postcode} solicitors for the above named Applicant, "
    "MAKE OATH and say as follows:"
)


PARAGRAPH_MAP = {
    "statement_of_line": 0,
    "statement_no": 1,
    "dated_line": 2,
    "court_line": 4,
    "case_no_line": 6,
    "matter_line": 8,
    "between_line": 9,
    "applicant_line": 11,
    "and_line": 13,
    "respondent_line": 15,
    "title_line": 17,
    "intro_line_1": 19,
    "intro_line_2": 20,
    "age_line": 22,
    "service_line": 24,
    "doc_line_1": 27,
    "doc_line_2": 28,
    "doc_line_3": 29,
    "doc_line_4": 30,
    "doc_line_5": 31,
    "body_line_1": 33,
    "body_line_2": 35,
    "body_line_3": 36,
    "truth_line_1": 38,
    "truth_line_2": 40,
    "truth_line_3": 41,
    "signature_line": 45,
}


def set_paragraph(paragraph, text: str) -> None:
    paragraph.text = text


def build_lines(payload: dict) -> dict:
    documents = list(payload.get("documents", []))
    body = list(payload.get("body", []))

    while len(documents) < 5:
        documents.append("")
    while len(body) < 3:
        body.append("")

    statement_of = payload["statement_of"]
    applicant = payload["applicant"]
    respondent = payload["respondent"]
    dated = payload["dated"]
    court = printable_court(payload["court"]).strip() or COURT_TO_CONFIRM
    case_no = payload["case_no"]
    matter = payload.get("matter") or " ".join(matter_lines(payload.get("order_codes") or ())) or FAMILY_LAW_ACT_LINE
    signer = payload["signer"]
    signer_role = payload.get("signer_role", DEFAULT_SIGNER_ROLE)
    signer_office = payload.get("signer_office", DEFAULT_SIGNER_OFFICE)
    age_line = payload.get("age_line", "That I am over sixteen years of age")
    service_line = payload["service_line"]
    signature_date = payload["signature_date"]

    return {
        "statement_of_line": f"\t                                                                                    Filed on behalf of: Applicant\t\t\t\t\t\t            Statement of: {statement_of}",
        "statement_no": "\t\t\t\t\t\t\t\tStatement No: 1",
        "dated_line": f"                                                                                              Dated: {dated}",
        "court_line": court_line(court).upper(),
        "case_no_line": f"                                                                                                      CASE NO: {case_no}",
        "matter_line": matter,
        "between_line": "BETWEEN",
        "applicant_line": f"  {applicant}  – Applicant",
        "and_line": "AND",
        "respondent_line": f"\t                                     {respondent} – Respondent",
        "title_line": "STATEMENT OF SERVICE",
        "intro_line_1": f"I, {statement_of} acting on behalf of {signer_role}",
        "intro_line_2": signer_office,
        "age_line": age_line,
        "service_line": service_line,
        "doc_line_1": documents[0],
        "doc_line_2": documents[1],
        "doc_line_3": documents[2],
        "doc_line_4": documents[3],
        "doc_line_5": documents[4],
        "body_line_1": body[0],
        "body_line_2": body[1],
        "body_line_3": body[2],
        "truth_line_1": ' "I believe the facts in this witness statement are true,',
        "truth_line_2": "I understand that proceedings for contempt of court may be brought against anyone who makes, or causes to be made, a false statement in a document verified by a statement of truth without an honest belief in its truth\"",
        "truth_line_3": "",
        "signature_line": f"{signer.upper()}……………………………………     Dated……{signature_date}",
    }


def populate_docx(precedent: Path, output: Path, payload: dict) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(precedent, output)
    doc = Document(output)
    lines = build_lines(payload)

    for key, index in PARAGRAPH_MAP.items():
        if index >= len(doc.paragraphs):
            raise RuntimeError(f"Precedent missing paragraph index {index} for {key}")
        set_paragraph(doc.paragraphs[index], lines.get(key, ""))

    doc_properties.stamp(doc, created=True)
    doc.save(output)


def build_pdf_fields(payload: dict) -> dict:
    documents = [line for line in payload.get("documents", []) if line]
    body = list(payload.get("body", []))
    while len(body) < 3:
        body.append("")

    court = printable_court(payload["court"]).strip() or COURT_TO_CONFIRM
    court = court_line(court).replace("In the ", "The ", 1)

    means_lines = [line for line in body[1:] if line]

    capacity = payload.get("pdf_capacity_line", "solicitor for the applicant")

    return {
        "Text1": payload["case_no"],
        "Text2": payload["applicant"],
        "Text3": payload["respondent"],
        "Text5": court,
        "1": body[0],
        "2": "\n".join(means_lines),
        "3": "\n".join(documents),
        "Text4": capacity,
        "4": payload["signature_date"],
    }


def populate_pdf(precedent: Path, output: Path, payload: dict) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    reader = PdfReader(str(precedent))
    writer = PdfWriter()
    writer.append(reader)
    writer.set_need_appearances_writer(True)
    writer.update_page_form_field_values(writer.pages[0], build_pdf_fields(payload))
    with output.open("wb") as handle:
        writer.write(handle)


def populate(precedent: Path, output: Path, payload: dict) -> None:
    if precedent.suffix.lower() == ".pdf":
        populate_pdf(precedent, output, payload)
        return
    populate_docx(precedent, output, payload)


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a Statement of Service draft from a compatible precedent docx or pdf.")
    parser.add_argument("--precedent", required=True, help="Path to precedent .docx or .pdf")
    parser.add_argument("--output", required=True, help="Path to output .docx or .pdf")
    parser.add_argument("--payload", required=True, help="Path to JSON payload")
    args = parser.parse_args()

    precedent = Path(args.precedent)
    output = Path(args.output)
    payload_path = Path(args.payload)

    if not precedent.exists():
        raise SystemExit(f"Precedent not found: {precedent}")
    if not payload_path.exists():
        raise SystemExit(f"Payload not found: {payload_path}")

    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    populate(precedent, output, payload)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
