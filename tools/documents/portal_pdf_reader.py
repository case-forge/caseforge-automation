#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import pdfplumber
from pypdf import PdfReader

from documents.c100_field_map import FIELD_MAP

_SUB_RE = re.compile(r"^(Child|Applicant|Respondent|Allegation)\s*(\d+)\s*:?$", re.I)
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_OFF = {"", "/off", "off", "no", "false", "none"}


def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("’", "'")).strip()


@dataclass(frozen=True)
class PortalRow:
    section: str
    label: str
    value: str


@dataclass
class PortalForm:
    form: str
    rows: list[PortalRow]

    def find(self, section: str, label: str, nth: int = 0) -> PortalRow | None:
        sec, lab = _clean(section).casefold(), _clean(label).casefold()
        hits = [r for r in self.rows if r.section.casefold().startswith(sec) and r.label.casefold().startswith(lab)]
        return hits[nth] if nth < len(hits) else None


def build_rows(events: list[tuple[str, Any]]) -> tuple[str, list[PortalRow]]:
    form, trail, rows = "", [], []
    last_heading = ""
    for kind, payload in events:
        if kind == "heading":
            text = _clean(payload)
            if not form and re.fullmatch(r"C\d+[A-Z]?", text):
                form = text
                continue
            if last_heading.casefold() == "date" and re.fullmatch(r"\d{1,2} [A-Za-z]{3,9} \d{4}", text):
                rows.append(PortalRow(" > ".join(trail), "Date", text))
                last_heading = ""
                continue
            last_heading = text
            m = _SUB_RE.match(text)
            trail = (trail[:1] if trail else []) + [f"{m.group(1).capitalize()} {m.group(2)}"] if m else [text]
        elif kind == "table":
            for cells in payload:
                cells = [_clean(c) for c in cells]
                if not any(cells):
                    continue
                label, value = cells[0], " ".join(c for c in cells[1:] if c)
                if not label and rows:
                    prev = rows[-1]
                    rows[-1] = PortalRow(prev.section, prev.label, f"{prev.value} {value}".strip())
                elif label:
                    rows.append(PortalRow(" > ".join(trail), label, value))
        elif kind == "text" and last_heading.casefold() == "date":
            rows.append(PortalRow(" > ".join(trail), "Date", _clean(payload)))
            last_heading = ""
    return form, rows


def _inside(word: dict[str, Any], boxes: list[tuple[float, float, float, float]]) -> bool:
    return any(b[0] - 1 <= word["x0"] and word["x1"] <= b[2] + 1 and b[1] - 1 <= word["top"] and word["bottom"] <= b[3] + 1 for b in boxes)


def _page_events(page: Any) -> list[tuple[float, str, Any]]:
    tables = page.find_tables()
    boxes = [t.bbox for t in tables]
    out: list[tuple[float, str, Any]] = [(t.bbox[1], "table", t.extract()) for t in tables]
    lines: dict[int, list[dict[str, Any]]] = {}
    for w in page.extract_words(extra_attrs=["fontname", "size"]):
        if not _inside(w, boxes):
            lines.setdefault(round(w["top"]), []).append(w)
    for top, words in sorted(lines.items()):
        text = " ".join(w["text"] for w in words)
        bold = all("Bold" in w["fontname"] for w in words)
        if bold:
            out.append((top, "heading", text))
        elif words[0]["size"] < 10:
            out.append((top, "text", text))
    out.sort(key=lambda e: e[0])
    return out


def read_portal_pdf(path: str | Path) -> PortalForm:
    events: list[tuple[str, Any]] = []
    with pdfplumber.open(str(path)) as pdf:
        for page in pdf.pages:
            events += [(kind, payload) for _top, kind, payload in _page_events(page)]
    form, rows = build_rows(events)
    if form not in ("C100", "C1A"):
        raise ValueError(f"not a portal C100 or C1A print (title read as {form!r})")
    return PortalForm(form, rows)



def _ticked(value: Any) -> bool:
    return str(value if value is not None else "").strip().lower() not in _OFF


def paper_values(path: str | Path, form: str) -> dict[str, str]:
    fields = PdfReader(str(path)).get_fields() or {}

    def read(name: str) -> str:
        field = fields.get(name) or {}
        value = field.get("/V")
        if field.get("/FT") == "/Btn":
            return "Yes" if _ticked(value) else ""
        return _clean(value) if value is not None else ""

    if form == "C100":
        return {key: read(name) for key, name in FIELD_MAP.items()}
    return {name: read(name) for name in fields}



@dataclass(frozen=True)
class Link:
    topic: str
    section: str
    labels: tuple[str, ...]
    kind: str
    paper: Any
    nth: int = 0


def _c100_links() -> list[Link]:
    L: list[Link] = [
        Link("Order applied for", "Type of application", ("Order(s) applied for",), "choice", {
            "order_type_child_arrangements": "Child Arrangements Order", "order_type_prohibited_steps": "Prohibited Steps Order", "order_type_specific_issue": "Specific Issue Order"}),
        Link("Nature of the order sought", "Type of application", ("Information on the type of order",), "narrative", ("order_sought_nature",)),
        Link("Why the application is made (5.4)", "Type of application", ("Details of previous parenting plan",), "narrative", ("why_application",)),
        Link("Urgent or without notice hearing (A3)", "Hearing urgency", ("Is the case urgent",), "yesno", ("hearing_urgent_without_notice", "hearing_urgent_without_notice_no")),
        Link("Reasons for urgency (6.2)", "Hearing urgency", ("How soon the case needs",), "narrative", ("urgent_hearing_reasons",)),
        Link("Efforts to put respondent on notice (6.4)", "Hearing urgency", ("What efforts have you made to notify",), "narrative", ("notify_efforts",)),
        Link("Without notice hearing (6.6 or 6.7)", "Hearing urgency", ("Do you need a without notice hearing",), "any", ("frustrate_order_yes", "frustrate_order_reasons_yes")),
        Link("Reasons for without notice (6.5 and 6.7)", "Hearing urgency", ("Reasons for the application to be considered without notice",), "narrative", ("without_notice_reasons", "frustrate_order_reasons")),
    ]
    for label, key in (("Any form of domestic abuse", "risk_domestic_abuse"), ("Child abduction", "risk_child_abduction"), ("Child abuse", "risk_child_abuse"),
                       ("Drugs, alcohol or substance abuse", "risk_drugs_alcohol"), ("Other safety or welfare concerns", "risk_other_safety_welfare")):
        L.append(Link(f"Risk of harm: {label.lower()}", "Allegations of harm", (label,), "yesno", (key, key + "_no")))
    for n in (1, 2):
        sec = f"Child's details > Child {n}"
        L += [Link(f"Child {n} first name", sec, ("First name(s)",), "text", (f"child{n}_first_name",)),
              Link(f"Child {n} last name", sec, ("Last name",), "text", (f"child{n}_last_name",)),
              Link(f"Child {n} date of birth", sec, ("Date of birth",), "date", (f"child{n}_dob",)),
              Link(f"Child {n} sex", sec, ("Gender",), "tick", {f"child{n}_male": "Male", f"child{n}_female": "Female"}),
              Link(f"Child {n} order applied for", sec, ("Order(s) applied for",), "text", (f"child{n}_order_type",))]
    for who, sec, pre in (("Applicant", "Applicant's details > Applicant 1", "applicant1"), ("Respondent", "Respondent's details > Respondent 1", "respondent1")):
        sexes = {f"{pre}_male": "Male", f"{pre}_female": "Female"} if pre == "applicant1" else {"respondent1_male": "Male"}
        L += [Link(f"{who} first name", sec, ("First name",), "text", (f"{pre}_dup_first_name",)),
              Link(f"{who} last name", sec, ("Last name",), "text", (f"{pre}_dup_last_name",)),
              Link(f"{who} date of birth", sec, ("Date of birth (using",), "date", (f"{pre}_dob",)),
              Link(f"{who} sex", sec, ("Gender",), "tick", sexes),
              Link(f"{who} address", sec, ("Address:" if pre == "applicant1" else "Current address:",), "address",
                   tuple(f"{pre}_{p}" for p in ("address_line1", "address_line2", "address_line3", "county", "postcode"))),
              Link(f"{who} phone", sec, ("Contact number:",), "text", (f"{pre}_phone",)),
              Link(f"{who} email", sec, ("Email address (if available)",), "text", (f"{pre}_email",))]
    L += [
        Link("Solicitor's reference", "Applicant's solicitor details", ("Solicitor reference",), "text", ("solicitor_reference",)),
        Link("MIAM attended (2.2)", "Mediation Information", ("Has the applicant attended",), "yesno", ("q2_2_yes", "q2_2_no")),
        Link("MIAM exemption claimed (2.3)", "Mediation Information", ("Is the applicant claiming exemption",), "yesno", ("q2_3_yes", "q2_3_no")),
        Link("MIAM exemption grounds", "MIAM exemption details", ("Why is the applicant not attending",), "choice", {
            "miam_exemption_domestic_abuse": "Domestic abuse", "miam_exemption_urgency": "Urgency", "miam_exemption_other": "Other"}),
        Link("Other proceedings about the children (A4)", "MIAM exemption details", ("Are there other proceedings",), "yesno", ("hearing_a4_yes", "hearing_a4_no")),
        Link("International element (A7)", "International element", ("Do you have any reason to believe that any",), "yesno", ("hearing_a7_yes", "hearing_a7_no")),
        Link("Welsh language (A8)", "Welsh language requirements", ("Does any person in this case want",), "yesno", ("hearing_a8_yes", "hearing_a8_no")),
        Link("Statement of truth date", "Date", ("Date",), "date", ("statement_date",)),
    ]
    return L


def _c1a_links() -> list[Link]:
    L: list[Link] = [
        Link("Full name", "About the person completing", ("Full name",), "text", ("your full name",)),
        Link("Sex of person completing", "About the person completing", ("Gender",), "tick", {"Gender - male": "Male", "Gender - female": "Female"}),
        Link("Solicitor's reference", "Applicant's solicitor details", ("Solicitor reference",), "text", ("Your solicitor's reference",)),
        Link("Domestic abuse alleged", "Allegations of harm", ("Are there allegations of any form of domestic abuse",), "any", tuple(
            f"abuse you have experienced - {t}" for t in ("physical", "emotional", "psychological", "sexual", "financial"))),
        Link("Child abuse alleged", "Allegations of harm", ("Are there allegations of any form of child abuse",), "any", tuple(
            f"abuse children have experienced - {t}" for t in ("physical", "emotional", "psychological", "sexual", "financial"))),
        Link("Abduction alleged", "Allegations of harm", ("Are there allegations of child abduction",), "yesno", ("Risk of abduction - yes", "Risk of abduction - no")),
        Link("Other concerns", "Other concerns", ("Do you have any other concerns",), "yesno", (
            "other concerns about your child(ren)’s safety and wellbeing - yes", "other concerns about your child(ren)’s safety and wellbeing - no")),
        Link("Orders or steps wanted", "Other concerns", ("What steps or orders",), "narrative", ("what orders you want",)),
        Link("Unsupervised contact", "Child contact", ("Do you agree to the child(ren) spending unsupervised",), "yesno", ("agree to unsupervised time - yes", "agree to unsupervised time - no")),
        Link("Supervised contact", "Child contact", ("Do you agree to the child(ren) spending supervised",), "yesno", ("agree to supervised time - yes", "agree to supervised time - no")),
        Link("Other contact", "Child contact", ("Do you agree to the child having other forms",), "yesno", ("agree to other contact - yes", "agree to other contact - no")),
        Link("Statement of truth date", "Date", ("Date",), "date", ("Text9", "Text10", "Text11")),
    ]
    for n in (1, 2, 3):
        sec = f"Child's details > Child {n}"
        L += [Link(f"Child {n} name", sec, ("First names", "Last name"), "text", (f"Name of children - {n}",)),
              Link(f"Child {n} date of birth", sec, ("Date of birth",), "date", tuple(f"Child {n} date of birth - {p}" for p in ("DD", "MM", "YYYY"))),
              Link(f"Child {n} sex", sec, ("Gender",), "tick", {f"Child {n} - male": "Male", f"Child {n} - female": "Female"})]
    for n in (1, 2, 3, 4):
        sec = f"Domestic abuse: behaviours > Allegation {n}"
        L += [Link(f"Domestic abuse {n}: what happened", sec, ("Describe the nature",), "narrative", (f"Nature of behaviour - {n}",)),
              Link(f"Domestic abuse {n}: when", sec, ("When did the behaviour start",), "narrative", (f"Timing of abuse - {n}",)),
              Link(f"Domestic abuse {n}: help sought", sec, ("Who did they seek help from",), "narrative", (f"Who sought help from - {n}", f"Action taken - {n}"))]
    return L


LINKS: dict[str, list[Link]] = {"C100": _c100_links(), "C1A": _c1a_links()}


def paper_keys(form: str) -> set[str]:
    keys: set[str] = set()
    for link in LINKS[form]:
        keys |= set(link.paper) if isinstance(link.paper, dict) else {k for k in link.paper if k}
    return keys


def _norm_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _clean(text).casefold()).strip()


def _norm_date(text: str) -> str:
    t = _clean(text)
    if m := re.fullmatch(r"(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})", t):
        return date(int(m.group(3)), _MONTHS[m.group(2).casefold()], int(m.group(1))).isoformat()
    digits = re.sub(r"\D", "", t)
    if len(digits) == 8:
        try:
            return date(int(digits[4:]), int(digits[2:4]), int(digits[:2])).isoformat()
        except ValueError:
            return t
    return t


def _paper_side(link: Link, paper: dict[str, str]) -> str:
    keys = link.paper
    if link.kind == "yesno":
        yes_key, no_key = keys
        return "Yes" if yes_key and paper.get(yes_key) else "No" if no_key and paper.get(no_key) else ""
    if link.kind == "any":
        return "Yes" if any(paper.get(k) for k in keys) else "No"
    if link.kind in ("choice", "tick"):
        picked = [label for key, label in keys.items() if paper.get(key)]
        return "; ".join(picked)
    if link.kind == "date":
        parts = [paper.get(k, "") for k in keys]
        if len(parts) == 3:
            return f"{parts[0].zfill(2)}{parts[1].zfill(2)}{parts[2]}" if all(parts) else ""
        return parts[0]
    return " ".join(p for p in (paper.get(k, "") for k in keys) if p)


def _portal_side(link: Link, portal: PortalForm) -> str:
    values = []
    for label in link.labels:
        row = portal.find(link.section, label, link.nth)
        values.append(row.value if row else "")
    value = " ".join(v for v in values if v)
    if link.kind == "choice":
        return "; ".join(sorted(p.strip() for p in value.split("•") if p.strip()))
    return value


def _same(link: Link, portal_value: str, paper_value: str) -> bool:
    if link.kind == "date":
        return _norm_date(portal_value) == _norm_date(paper_value)
    if link.kind == "choice":
        return sorted(_norm_text(x) for x in portal_value.split(";") if x.strip()) == sorted(_norm_text(x) for x in paper_value.split(";") if x.strip())
    if link.kind == "address":
        strip = lambda s: _norm_text(s.replace("United Kingdom", ""))
        return strip(portal_value) == strip(paper_value)
    return _norm_text(portal_value) == _norm_text(paper_value)


def compare(portal: PortalForm, paper: dict[str, str]) -> dict[str, Any]:
    rows, used = [], set()
    for link in LINKS[portal.form]:
        p_val, q_val = _portal_side(link, portal), _paper_side(link, paper)
        for label in link.labels:
            row = portal.find(link.section, label, link.nth)
            if row:
                used.add(id(row))
        if not p_val and not q_val:
            status = "both blank"
        elif not q_val:
            status = "portal only"
        elif not p_val:
            status = "paper only"
        elif _same(link, p_val, q_val):
            status = "same"
        else:
            status = "differs (narrative)" if link.kind == "narrative" else "differs"
        rows.append({"topic": link.topic, "portal": p_val, "paper": q_val, "status": status})
    return {"rows": rows, "unmapped": [{"section": r.section, "label": r.label, "value": r.value} for r in portal.rows if id(r) not in used]}


def coverage(paper_pdf: str | Path, report: dict[str, Any]) -> dict[str, int]:
    fields = PdfReader(str(paper_pdf)).get_fields() or {}
    filled = sum(1 for f in fields.values() if _ticked(f.get("/V")))
    return {"widgets": len(fields), "filled": filled, "linked_to_portal": len(report["rows"])}


def render(report: dict[str, Any]) -> str:
    out = [f"{r['status']:<20} {r['topic']}\n    portal: {r['portal'][:110]}\n    paper:  {r['paper'][:110]}" for r in report["rows"] if r["status"] != "both blank"]
    out.append(f"\nPortal rows no link covers: {len(report['unmapped'])}")
    out += [f"  {u['section']} | {u['label'][:60]}" for u in report["unmapped"]]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read a portal C100/C1A PDF; with --paper, compare it with a paper form.")
    parser.add_argument("portal_pdf")
    parser.add_argument("--paper", help="the paper C100 or C1A PDF to compare with")
    parser.add_argument("--json", action="store_true", help="print JSON, not text")
    args = parser.parse_args(argv)
    portal = read_portal_pdf(args.portal_pdf)
    if not args.paper:
        data: Any = {"form": portal.form, "rows": [r.__dict__ for r in portal.rows]}
        print(json.dumps(data, indent=1) if args.json else "\n".join(f"{r.section} | {r.label} | {r.value[:100]}" for r in portal.rows))
        return 0
    report = compare(portal, paper_values(args.paper, portal.form))
    report["coverage"] = coverage(args.paper, report)
    print(json.dumps(report, indent=1) if args.json else render(report) + f"\nPaper form: {report['coverage']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
