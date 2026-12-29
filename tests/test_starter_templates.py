from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from docx import Document
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

CLIENT = {"canonical_name": "Jane Example", "client_name": "Jane Example", "respondent_name": "John Sample", "company_reference": "261228/01FL", "order_type": "NMO",
          "order_codes": ["NMO"]}


def _text(path: Path) -> str:
    return "\n".join(p.text for p in Document(str(path)).paragraphs)


def test_a_statement_is_cleaned_into_the_template(tmp_path):
    from documents import ws_cleanup

    draft = Document()
    for line in ("IN THE FAMILY COURT", "FIRST WITNESS STATEMENT OF JANE EXAMPLE", "I, Jane Example, will say as follows:",
                 "1. I make this statement to support my application for a non-molestation order.",
                 "2. The Respondent, John Sample, and I lived together until March 2026.", "RECENT EVENTS",
                 "3. On 1 December 2026 he came to my home and shouted at me.", "STATEMENT OF TRUTH",
                 "I believe that the facts stated in this witness statement are true.", "Signed: ......", "Dated: ......"):
        draft.add_paragraph(line)
    draft.save(str(tmp_path / "draft.docx"))
    data = {"ClientName": "Jane Example", "RespondentName": "John Sample", "ClientRole": "Applicant", "WitnessStatementOrdinal": "First",
            "InternalCaseReferenceNumber": "261228/01FL", "FamilyMatters": "", "OrderCodes": "NMO"}
    ws_cleanup.clean(tmp_path / "draft.docx", tmp_path / "out.docx", data, recorded_court="Family Court at Reading")
    text = _text(tmp_path / "out.docx")
    assert "shouted at me" in text and "{{" not in text and "[Insert" not in text and "Non-Molestation Order" in text


def test_a_notice_of_acting_and_a_plain_letter(tmp_path):
    from documents import letterhead
    from onboarding import notice_of_acting

    path, _ = notice_of_acting.populate_notice_docx(tmp_path / "notice.docx", CLIENT)
    assert "TAKE NOTICE" in _text(path) and "{{" not in _text(path)
    letterhead.render_letterhead_docx(tmp_path / "letter.docx", CLIENT, ["2 Sample Road", "Exampletown", "ZZ99 9ZZ"], "Your papers are enclosed.")
    text = _text(tmp_path / "letter.docx")
    assert "Your papers are enclosed." in text and "{{" not in text


def test_every_email_loads_the_way_its_step_loads_it():
    from onboarding.pipeline import court_chaser, court_common, legal_aid_declaration, step_court_email, step_email
    from startup import startup_counsel_followup as counsel

    folder = ROOT / "templates" / "Email Templates"
    for name in {*step_email.TEMPLATE_FOR.values(), step_email.AMEND_PAGE_TEMPLATE, step_email.AMENDED_PAGE_TEMPLATE, step_email.AMEND_ONLY_PAGE_TEMPLATE}:
        assert step_email.load_template("", name)[0], name
    for base in step_court_email._TEMPLATES.values():
        for tail in ("", "-c8"):
            assert court_common.load_template(f"{base}{tail}.eml")[0]
    for path in folder.glob("*.eml"):
        assert court_common.load_template(path.name)[1].startswith("<html"), path.name
    assert legal_aid_declaration.load_email()[0]
    assert "{{COURT_NAME}}" in counsel.extract_subject_and_html(folder / "request-for-counsel.eml")[1]
    _, body = court_common.load_template("court-chaser-order-not-received.eml")
    assert "to us only" in court_chaser.for_us(body, only=True)


def test_the_standing_papers_and_the_advice_blocks_are_there():
    from agents import ccl_pipeline
    from onboarding.pipeline import standing_papers

    assert len(standing_papers.attachments()) == 2
    assert set(ccl_pipeline._parse_advice_blocks()) == {"NMO", "PSO", "CAO", "OO", "SIO"}


@pytest.mark.parametrize("form, blank", [("c100", "C100_0626_save.pdf"), ("c1a", "C1A_0626_save.pdf")])
def test_an_empty_case_claims_nothing_on_a_court_form(tmp_path, form, blank):
    from importlib import import_module

    module = import_module(f"documents.fill_{form}_pdf")
    out = tmp_path / f"{form}.pdf"
    getattr(module, f"fill_{form}")(template=ROOT / "templates" / "PDF Templates" / blank, output=out, facts={})
    ticked = [k for k, f in PdfReader(str(out)).get_fields().items() if f.get("/FT") == "/Btn" and f.get("/V") not in (None, "", "/Off")]
    assert len(ticked) == 3, ticked


def test_an_fl401_from_two_names(tmp_path):
    (tmp_path / "facts.json").write_text(json.dumps({"applicant_name": "Jane Example", "respondent_name": "John Sample"}))
    done = subprocess.run([sys.executable, "documents/fill_fl401_pdf.py", "--output", str(tmp_path / "f.pdf"), "--fallback-json", str(tmp_path / "facts.json")],
                          cwd=ROOT / "tools", capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-800:]
    fields = PdfReader(str(tmp_path / "f.pdf")).get_fields()
    ticked = [k for k, f in fields.items() if f.get("/FT") == "/Btn" and f.get("/V") not in (None, "", "/Off")]
    assert len(ticked) == 3, ticked
    assert any("Example" in str(f.get("/V")) for f in fields.values())


def test_nothing_is_sent_out_of_the_box():
    policy = json.loads((ROOT / "deploy/azure/mail-send-gate/policy.json").read_text(encoding="utf-8"))
    assert policy["kinds"] and not any(kind["enabled"] for kind in policy["kinds"].values())
    from onboarding.pipeline import send_gate

    assert send_gate.DEFAULT_URL.split("/")[2].endswith(".invalid")
