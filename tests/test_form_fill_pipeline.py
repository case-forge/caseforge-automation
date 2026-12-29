import json
import sys
from pathlib import Path

import pytest
from docx import Document
from pypdf import PdfReader
from reportlab.pdfgen import canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from documents import form_fill_pipeline as ffp


class _Result:
    def __init__(self, text, ok=True):
        self.text, self.ok, self.attempts, self.usage = text, ok, [], {}


def _statement(path: Path) -> Path:
    doc = Document()
    for text in ("IN THE FAMILY COURT", "FIRST WITNESS STATEMENT OF TESTA FAKENAME", "I, Testa Fakename, will say as follows:",
                 "1.\tThe Respondent, Rory Fakename, lives at 9 Test Street.", "WITHOUT NOTICE",
                 "2.\tOn 1 October 2026 he shouted at our son, Kit. This was reported to the police (crime ref: 26000012345).",
                 "STATEMENT OF TRUTH", "I believe that the facts stated in this witness statement are true.", "SIGNED:___"):
        doc.add_paragraph(text)
    doc.save(str(path))
    return path


def _form(path: Path, *, prefill: str = "") -> Path:
    c = canvas.Canvas(str(path))
    c.drawString(60, 760, "1.1 Respondent")
    c.drawString(60, 730, "Full name")
    c.acroForm.textfield(name="Text1", x=60, y=700, width=200, height=20, borderWidth=0)
    c.drawString(60, 670, "Date of incident")
    c.acroForm.textfield(name="Text2", x=60, y=640, width=100, height=20, maxlen=8, borderWidth=0)
    c.drawString(90, 600, "Reported to police")
    c.acroForm.checkbox(name="Box1", x=60, y=595, size=14, borderWidth=0)
    c.drawString(60, 560, "Firm name")
    c.acroForm.textfield(name="Firm", x=60, y=530, width=200, height=20, value=prefill, borderWidth=0)
    c.save()
    return path


def test_statement_paragraphs_mark_the_heading_keep_the_body_and_drop_truth_and_signature(tmp_path):
    assert ffp.statement_paragraphs(_statement(tmp_path / "s.docx")) == [
        "[heading] IN THE FAMILY COURT",
        "[heading] FIRST WITNESS STATEMENT OF TESTA FAKENAME",
        "[heading] I, Testa Fakename, will say as follows:",
        "1. The Respondent, Rory Fakename, lives at 9 Test Street.",
        "WITHOUT NOTICE",
        "2. On 1 October 2026 he shouted at our son, Kit. This was reported to the police (crime ref: 26000012345).",
    ]


def test_dates_the_statement_does_not_state_are_dropped_from_the_facts():
    statement = "On 1 October 2026 he shouted. In May 2026 it happened. Born 3 August 2001."
    removed = []
    facts = {"a": "2026-10-01", "b": "2026-01-01", "c": "2026-05", "d": "2026-06", "e": ["2001-08-03", "2001-08-04"], "f": "not a date"}
    kept = ffp.drop_unsupported_dates(facts, statement, removed)
    assert kept == {"a": "2026-10-01", "b": None, "c": "2026-05", "d": None, "e": ["2001-08-03", "2001-08"], "f": "not a date"}
    assert removed == ["2026-01-01", "2026-06", "2001-08-04"]


def test_the_catalogue_leaves_out_fields_the_firm_already_filled(tmp_path):
    names = [e["name"] for e in ffp.catalogue(_form(tmp_path / "f.pdf", prefill="Test Firm"))]
    assert "Firm" not in names and {"Text1", "Text2", "Box1"} <= set(names)


def test_check_and_fill_drops_bad_ids_compacts_dates_ticks_only_true_and_flags_ungrounded(tmp_path):
    form = _form(tmp_path / "f.pdf")
    entries = ffp.catalogue(form)
    ids = {e["name"]: str(e["id"]) for e in entries}
    facts = {"respondent": {"full_name": "Rory Fakename"}, "incidents": [{"date": "2026-10-01"}]}
    statement = "On 1 October 2026 Rory Fakename shouted."
    result = {"fills": {ids["Text1"]: "Rory Fakename", ids["Text2"]: "01/10/2026", ids["Box1"]: "yes", "999": "x"}, "tbc": {ids["Box1"]: "unclear"}}
    out = tmp_path / "o.pdf"
    report = ffp.check_and_fill(result, entries, statement, facts, form_pdf=form, out_pdf=out)
    fields = PdfReader(out).get_fields()
    assert fields["Text1"]["/V"] == "Rory Fakename" and fields["Text2"]["/V"] == "01102026"
    assert fields["Box1"].get("/V") in (None, "", "/Off")
    assert {d["why"] for d in report["dropped"]} >= {"not a field in the catalogue"} and len(report["tbc"]) == 1
    invented = ffp.check_and_fill({"fills": {ids["Text1"]: "Someone Else"}}, entries, statement, facts, form_pdf=form, out_pdf=tmp_path / "o2.pdf")
    assert [u["value"] for u in invented["ungrounded"]] == ["Someone Else"] and invented["filled"] == []


def test_a_value_longer_than_its_box_is_dropped_not_squeezed(tmp_path):
    form = _form(tmp_path / "f.pdf")
    entries = ffp.catalogue(form)
    date_id = str(next(e["id"] for e in entries if e["name"] == "Text2"))
    report = ffp.check_and_fill({"fills": {date_id: "1 October 2026 and more"}}, entries, "1 October 2026 and more", {}, form_pdf=form, out_pdf=tmp_path / "o.pdf")
    assert report["filled"] == [] and "longer than the box" in report["dropped"][0]["why"]


def test_the_two_stages_run_with_the_models_mocked(tmp_path, monkeypatch):
    form = _form(tmp_path / "f.pdf")
    monkeypatch.setitem(ffp.FORMS, "c100", form)
    calls = []

    def fake(role, prompt, **kw):
        calls.append(kw["model"])
        if "Witness statement:" in prompt:
            return _Result(json.dumps({"respondent": {"full_name": "Rory Fakename"}}))
        ids = {line.split(" | ")[3 if False else 4]: line.split(" | ")[0] for line in prompt.splitlines() if " | text | " in line}
        return _Result(json.dumps({"fills": {ids["Full name"]: "Rory Fakename"}, "tbc": {}}))

    monkeypatch.setattr(ffp.model_backend, "run_model", fake)
    report = ffp.run(_statement(tmp_path / "s.docx"), "c100", tmp_path / "o.pdf", cheap="cheap/x", strong="strong/y")
    assert calls == ["cheap/x", "strong/y"] and report["ok"]
    assert PdfReader(tmp_path / "o.pdf").get_fields()["Text1"]["/V"] == "Rory Fakename"


def test_a_failed_extraction_stops_before_the_second_model(tmp_path, monkeypatch):
    monkeypatch.setitem(ffp.FORMS, "c100", _form(tmp_path / "f.pdf"))
    monkeypatch.setattr(ffp.model_backend, "run_model", lambda *a, **k: _Result("not json"))
    report = ffp.run(_statement(tmp_path / "s.docx"), "c100", tmp_path / "o.pdf")
    assert report["ok"] is False and report["stage"] == "extract"


def test_the_forms_own_checklist_and_statement_of_truth_are_never_offered_to_a_model(tmp_path):
    c = canvas.Canvas(str(tmp_path / "f.pdf"))
    c.drawString(60, 760, "15.1 Have you completed Section 1 relating to the children")
    c.drawString(90, 735, "Yes")
    c.acroForm.checkbox(name="Done", x=60, y=730, size=14, borderWidth=0)
    c.drawString(60, 700, "Section 6 - Statement of truth")
    c.drawString(60, 680, "Full name")
    c.acroForm.textfield(name="TruthName", x=60, y=650, width=200, height=20, borderWidth=0)
    c.drawString(60, 620, "1.1 Respondent")
    c.drawString(60, 600, "Full name")
    c.acroForm.textfield(name="Name", x=60, y=570, width=200, height=20, borderWidth=0)
    c.save()
    assert [e["name"] for e in ffp.catalogue(tmp_path / "f.pdf")] == ["Name"]


def test_a_made_up_date_is_ungrounded_even_when_its_numbers_appear_elsewhere(tmp_path):
    form = _form(tmp_path / "f.pdf")
    entries = ffp.catalogue(form)
    date_id = str(next(e["id"] for e in entries if e["name"] == "Text2"))
    statement = "Born 31 January 2023. The incident was on 1 October 2026."
    wrong = ffp.check_and_fill({"fills": {date_id: "31/10/2026"}}, entries, statement, {}, form_pdf=form, out_pdf=tmp_path / "a.pdf")
    assert wrong["filled"] == [] and wrong["ungrounded"][0]["value"] == "31/10/2026"
    right = ffp.check_and_fill({"fills": {date_id: "01/10/2026"}}, entries, statement, {}, form_pdf=form, out_pdf=tmp_path / "b.pdf")
    assert [f["value"] for f in right["filled"]] == ["01102026"]


def test_the_prompts_tell_the_models_to_split_names_and_not_answer_from_silence():
    assert "first_names" in ffp.EXTRACT_SYSTEM and "last_name" in ffp.EXTRACT_SYSTEM
    assert "Silence is never an answer" in ffp.MAP_SYSTEM and "given names only" in ffp.MAP_SYSTEM


def test_the_catalogue_is_cut_at_the_forms_own_sections():
    def entry(i, question):
        return {"id": i, "page": 1, "question": question, "name": f"F{i}"}

    entries = [entry(0, "1.1 List the children"), entry(1, "1.1 List the children"), entry(2, ""), entry(3, "2.1 If you ticked Yes"),
               entry(4, "5 years, if known"), entry(5, "Section 6 - Statement of truth"), entry(6, "")]
    groups = ffp.section_groups(entries)
    assert [(t, [e["id"] for e in m]) for t, m in groups] == [
        ("1.1 List the children", [0, 1, 2]), ("2.1 If you ticked Yes", [3, 4]), ("Section 6 - Statement of truth", [5, 6])]


def test_sectioned_mapping_names_the_section_in_each_prompt(tmp_path, monkeypatch):
    form = _form(tmp_path / "f.pdf")
    monkeypatch.setitem(ffp.FORMS, "c100", form)
    prompts = []

    def fake(role, prompt, **kw):
        prompts.append(prompt)
        return _Result(json.dumps({"fills": {}, "tbc": {}}))

    monkeypatch.setattr(ffp.model_backend, "run_model", fake)
    ffp.map_facts({"x": 1}, ffp.catalogue(form), form="c100", model="m", sections=True)
    assert all("Section being completed:" in p for p in prompts) and len(prompts) >= 1


def test_a_persons_exclusions_and_overrides_are_applied_after_the_model(tmp_path):
    from pypdf import PdfReader

    form = _form(tmp_path / "f.pdf")
    entries = ffp.catalogue(form)
    ids = {e["name"]: str(e["id"]) for e in entries}
    facts = {"respondent": {"full_name": "Rory Fakename"}}
    out = tmp_path / "o.pdf"
    report = ffp.check_and_fill({"fills": {ids["Text1"]: "Rory Fakename"}}, entries, "Rory Fakename", facts, form_pdf=form, out_pdf=out,
                                exclude=["Text1"], overrides={"Text2": "01102026"})
    fields = PdfReader(out).get_fields()
    assert fields["Text1"].get("/V") in (None, "") and fields["Text2"]["/V"] == "01102026"
    assert report["excluded"] == ["Text1"] and report["overridden"] == ["Text2"]


def test_call_retries_once_then_gives_up(monkeypatch):
    calls = []

    def fake_run(role, prompt, **kw):
        calls.append(kw["timeout"])
        return _Result("", ok=False)

    monkeypatch.setattr(ffp.model_backend, "run_model", fake_run)
    parsed, meta = ffp._call("m", "s", "p", max_tokens=10)
    assert parsed == {} and meta["ok"] is False
    assert calls == [300, 300]


def test_call_does_not_retry_after_success(monkeypatch):
    results = iter([_Result("", ok=False), _Result('{"a": 1}')])
    monkeypatch.setattr(ffp.model_backend, "run_model", lambda *a, **k: next(results))
    parsed, meta = ffp._call("m", "s", "p", max_tokens=10)
    assert parsed == {"a": 1} and meta["ok"] is True



def test_the_fact_sheet_fills_what_the_statements_facts_leave_blank():
    sheet = {
        "facts": {
            "respondent.dob": {"value": "1988-06-15", "source": "statement"},
            "applicant.dob": {"value": "1990-03-02", "source": "intro"},
            "respondent.address": {"value": {"lines": ["1 Nowhere Lane"], "postcode": "ZZ1 1ZZ"}, "source": "intro"},
        },
        "children": [{"name": "Pip Examplewoman", "dob": "2019-12-19"}, {"name": "Ash Examplewoman", "dob": "2018-03-03"}],
    }
    facts = {"applicant": {"dob": "1991-01-01"}, "respondent": {"address": None}, "children": [{"full_name": "Pip Examplewoman", "dob": None}]}
    out, filled = ffp.with_fact_sheet(facts, sheet)
    assert out["children"][0]["dob"] == "2019-12-19"
    assert out["children"][1] == {"full_name": "Ash Examplewoman", "dob": "2018-03-03"}
    assert out["applicant"]["dob"] == "1991-01-01"
    assert out["respondent"] == {"address": "1 Nowhere Lane, ZZ1 1ZZ", "dob": "1988-06-15"}
    assert filled == ["children", "children.dob", "respondent.address", "respondent.dob"]
    assert facts["children"][0]["dob"] is None
    assert ffp.with_fact_sheet(facts, None) == (facts, [])


def test_reasons_for_urgency_name_only_the_kinds_of_abuse_and_read_the_same_for_every_client():
    kinds = {"applicant_abuse_types": ["physical", "emotional"], "children_abuse_types": ["emotional", "financial"],
             "urgent": True, "without_notice": True}
    one = {**kinds, "children": [{"full_name": "Kit Fakename"}], "incidents": [{"what": "On 3 November 2026 he slapped Kit"}],
           "applicant": {"full_name": "Testa Fakename"}}
    two = {**kinds, "children": [{"full_name": "Ann Other"}], "incidents": [], "applicant": {"full_name": "Zed Other"}}
    assert ffp.generic_reasons(one) == ffp.generic_reasons(two)
    got = ffp.generic_reasons(one)
    assert got["urgent_hearing_reasons"] == ("There is a risk of significant harm to the applicant and the child if the respondent "
                                             "is given notice, due to a history of physical, emotional and financial abuse.")
    assert got["without_notice_reasons"].endswith("due to a history of physical, emotional and financial abuse.")
    assert set(ffp.generic_reasons({**one, "without_notice": False})) == {"urgent_hearing_reasons"}
    assert ffp.generic_reasons({**one, "urgent": None, "without_notice": None}) == {}
    assert ffp.generic_reasons({"urgent": True, "applicant_abuse_types": []}) == {}


def test_6_2_and_6_5_are_the_codes_never_the_model():
    from documents import c100_field_map

    owned = ffp.code_owned_fields("c100", {})
    assert {c100_field_map.FIELD_MAP["urgent_hearing_reasons"], c100_field_map.FIELD_MAP["without_notice_reasons"]} <= owned
    assert c100_field_map.FIELD_MAP["notify_efforts"] not in owned
    out = ffp.derived_values("c100", {"urgent": True, "applicant_abuse_types": ["physical"]}, {}, matter={}, statement="")
    assert out["set"][c100_field_map.FIELD_MAP["urgent_hearing_reasons"]].endswith("due to a history of physical abuse.")
    assert c100_field_map.FIELD_MAP["without_notice_reasons"] not in out["set"]
    bare = ffp.derived_values("c100", {"urgent": True}, {}, matter={}, statement="")
    assert any(t["field"] == "6.2 reasons for urgency" for t in bare["tbc"])


def _relationships(facts, statement, matter=None):
    from documents import c100_field_map

    out = ffp.derived_values("c100", facts, {}, matter=matter or {}, statement=statement)
    row = c100_field_map.CHILD_ROW_FIELDS[0]
    return (out["set"].get(row["applicant_relationship"]), out["set"].get(row["respondent_relationship"]),
            out["set"].get(c100_field_map.FIELD_MAP["parents_names"]))


_JOINT = "I have two children with the Respondent. He was controlling."


def _facts(applicant_sex="", respondent_sex=""):
    return {"applicant": {"full_name": "Testa Fakename", "sex": applicant_sex},
            "respondent": {"full_name": "Rory Fakename", "sex": respondent_sex},
            "children": [{"full_name": "Kit Fakename", "dob": "2019-12-19"}]}


@pytest.mark.parametrize("applicant_sex, respondent_sex, expected", [
    ("female", "male", ("Mother", "Father")),
    ("female", "", ("Parent", "Parent")),
    ("", "male", ("Parent", "Parent")),
    ("", "", ("Parent", "Parent")),
])
def test_mother_or_father_only_when_both_sexes_are_known(applicant_sex, respondent_sex, expected):
    statement = _JOINT + (" She said so." if respondent_sex == "female" else "")
    applicant_word, respondent_word, parents = _relationships(_facts(applicant_sex, respondent_sex), statement)
    assert (applicant_word, respondent_word) == expected
    assert parents == f"Testa Fakename ({expected[0].lower()}) and Rory Fakename ({expected[1].lower()})"


def test_the_reasons_list_the_kinds_the_statement_names_and_no_others():
    statement = "He was physically violent and verbally abusive. He controlled the money."
    facts = {"urgent": True, "abuse_kinds_listed": ["Physical", "verbal", "emotional", "x1"], "applicant_abuse_types": ["financial"]}
    assert ffp.stated_kinds(facts, statement) == ["physical", "verbal"]
    assert ffp.generic_reasons(facts, "He was physical and verbal. ")["urgent_hearing_reasons"].endswith("due to a history of physical and verbal abuse.")
    assert "verbal" not in ffp.generic_reasons({**facts, "abuse_kinds_listed": ["physical", "emotional"]}, "physical and emotional")["urgent_hearing_reasons"]
    assert ffp.stated_kinds({"applicant_abuse_types": ["emotional", "physical"]}) == ["physical", "emotional"]
