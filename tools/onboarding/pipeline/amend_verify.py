from __future__ import annotations

import json
from typing import Any

from onboarding.pipeline import amend

JOB_VERIFY = "verify"
ROLE_VERIFIER = "critic"

_SYSTEM = (
    "You are the independent checker of an amendment to a client's draft witness statement in a family court. Another "
    "writer made the changes from the client's email below. For EACH changed paragraph you are shown BEFORE and AFTER. "
    "A paragraph is faithful ONLY when all of these hold: (1) every change in AFTER is something the client's email asks "
    "for or states; (2) no fact, date, name, number, event, person or feeling is added that the email does not give; "
    "(3) nothing comes from a QUESTION or request for advice the client put to the solicitor (such a question is not a "
    "fact); (4) the client's other words are unchanged; (5) the change the email asks for in this paragraph is made; "
    "(6) text taken out of BEFORE is only text the email contradicts, corrects or asks to remove. "
    "Also list any request in the email that none of the paragraphs shown applied (an empty list when all are covered). "
    'Answer with JSON only: {"paragraphs": [{"id": "p4", "faithful": true, "issue": ""}], "not_applied": ["..."]}. '
    "Put a short plain reason in issue when faithful is false."
)


def _shown(paragraph: dict[str, Any]) -> str:
    before = str(paragraph.get("before") or "") or "(none: this is a new paragraph)"
    after = "(this paragraph is removed)" if paragraph.get("delete") else str(paragraph.get("after") or "")
    return f"[{paragraph.get('id')}] BEFORE: {before}\n[{paragraph.get('id')}] AFTER: {after}"


def verify_prompt(email_text: str, paragraphs: list[dict[str, Any]]) -> str:
    return f"{_SYSTEM}\n\nTHE CLIENT'S EMAIL:\n{email_text.strip()}\n\nTHE CHANGED PARAGRAPHS:\n" + "\n\n".join(_shown(p) for p in paragraphs)


def verify(review: dict[str, Any], email_text: str, call: amend.CallModel) -> dict[str, Any]:
    paragraphs = [p for p in review.get("paragraphs") or [] if isinstance(p, dict) and p.get("id")]
    if not paragraphs:
        return {"ok": False, "checked": 0, "problems": [], "error": "no changed paragraph to check"}
    try:
        data = amend._json(str(call(JOB_VERIFY, ROLE_VERIFIER, verify_prompt(email_text, paragraphs)) or ""))
        rows = data.get("paragraphs") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError("no paragraphs list")
    except Exception as exc:
        return {"ok": False, "checked": 0, "problems": [], "error": f"the check could not be read ({type(exc).__name__})"}
    verdicts = {str(r.get("id")): r for r in rows if isinstance(r, dict)}
    problems: list[dict[str, str]] = []
    for p in paragraphs:
        verdict = verdicts.get(str(p["id"]))
        if verdict is None:
            problems.append({"id": str(p["id"]), "issue": "the checker did not answer for this paragraph"})
        elif verdict.get("faithful") is not True:
            problems.append({"id": str(p["id"]), "issue": str(verdict.get("issue") or "judged not faithful")[:300]})
    not_applied = data.get("not_applied") if isinstance(data, dict) else None
    for ask in [str(a).strip() for a in (not_applied or []) if str(a).strip()] if isinstance(not_applied, list) else []:
        problems.append({"id": "", "issue": f"a request was not applied: {ask[:200]}"})
    return {"ok": not problems, "checked": len(paragraphs), "problems": problems, "error": ""}


def verdict_text(result: dict[str, Any]) -> str:
    if result.get("ok"):
        return f"Checked by an independent model: all {result.get('checked')} changed paragraph(s) are faithful to the email."
    if result.get("error"):
        return f"Not verified: {result['error']}."
    return "Not verified: " + "; ".join((f"{p['id']}: " if p.get("id") else "") + p["issue"] for p in result.get("problems") or [])[:400]


def dumps(result: dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False)
