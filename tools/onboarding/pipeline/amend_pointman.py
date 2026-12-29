from __future__ import annotations

import re
from typing import Any, Sequence

from onboarding.pipeline import amend

JOB_PLAN, JOB_WORKER = "plan", "worker"
ROLE_PLANNER, ROLE_WORKER = "planner", "worker"
DESIGN_POINTMAN = "point_man"
DESIGNS = (DESIGN_POINTMAN,)


def _numbered(text_of: dict[int, str]) -> str:
    return "\n".join(f"[{n}] {t}" for n, t in sorted(text_of.items()))


def _items_block(items: list[dict[str, Any]]) -> str:
    rows = []
    for item in items:
        where = f"paragraph {item['para']}" if item.get("para") is not None else "no paragraph named"
        rows.append(f"- ({item['type']}, {where}) {item['client_words']}")
    return "\n".join(rows) or "- (none labelled: work from the email itself)"


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value not in (None, "", "null") else None
    except (TypeError, ValueError):
        return None


_RULES = (
    "OWNER'S RULES (binding):\n"
    "1. The client's LATEST email is treated as fact, even where it looks odd to you. Where an email conflicts with the "
    "statement, the statement changes to match the email. Where the emails conflict with each other, the later one wins.\n"
    "2. Any OTHER paragraph that repeats the old fact or now contradicts the new one is conformed too (a sentence saying "
    "the client was present when the email now says not; a later paragraph that repeats the old date). Search the whole "
    "statement for every paragraph that repeats or depends on a changed fact.\n"
    "3. Never ask the client a question. Never refuse, defer or flag a change. Decide and write it. No commentary.\n"
    "4. Keep the client's own words everywhere else: no rewording, no improving of style, no corrections of spelling or "
    "grammar, and no dropped words. Where something is added or changed, use the client's own wording from the emails as "
    "far as the statement's form (first person, past tense, the statement's date format) allows. Add no fact, detail, "
    "opinion or feeling that the emails or the statement do not give.\n"
    "5. Paragraphs that no email fact touches stay exactly as given, character for character.\n"
    "6. Delete, never relocate: text removed from one paragraph is NOT moved into another paragraph, and no event is "
    "attached to a date the emails do not give it. When a sentence is made untrue, delete or recast it using only facts in "
    "the emails; never replace it with new facts.\n"
    "7. Refer to the other party only as 'the Respondent' (never by name) and to the client as 'I'.\n"
    "8. Touch another paragraph only if it itself repeats a changed fact (a date, who was present, who fled and when, who "
    "was assaulted).\n"
    "9. British English.\n"
    "10. A question or request for advice the client puts to us (\"is it OK to say...\", \"should I...\", \"can you...\") is NOT "
    "a fact. Nothing in the statement changes because of it, and what it mentions is never used as a fact or a date.\n"
)


def _asked_block(asked: Sequence[str]) -> str:
    lines = [f"- {a.strip()}" for a in asked if str(a).strip()]
    return ("THE CLIENT'S QUESTIONS TO US (change nothing because of these; their content is not a fact):\n" + "\n".join(lines) + "\n\n") if lines else ""


def plan_prompt(text_of: dict[int, str], email_text: str, items: list[dict[str, Any]], asked: Sequence[str] = ()) -> str:
    return (
        "JOB: plan\n"
        "You plan the amendments to a client's draft witness statement for a family court, from the client's emails. "
        "Do not write the amended paragraphs. List (a) every fact the emails assert about the events (date, who was "
        "present, who did what, who was assaulted, where, reasons, who fled and when, ages), the later email winning on "
        "conflict; (b) EVERY paragraph that must be touched, including paragraphs that now contradict an asserted fact or "
        "repeat an old date, each with an exact instruction and the client's exact words to use. Another editor will make "
        "each change, seeing only that paragraph, your instruction and the facts.\n\n"
        + _RULES
        + '\nAnswer with JSON only:\n{"facts": ["..."], "assignments": [{"para": 4, "action": "edit", "instruction": "exactly what to change in '
        'this paragraph, including sentences to remove or recast", "client_words": "the client\'s exact words to use"}], '
        '"new_paragraphs": [{"text": "...", "client_words": "..."}]}\n'
        'Use "action": "delete" only when the whole paragraph must go (nothing of it stays true); otherwise "edit".\n'
        "A new paragraph is only for something the client asks to add that belongs in no existing paragraph.\n\n"
        f"THE STATEMENT:\n{_numbered(text_of)}\n\nTHE CLIENT'S EMAIL:\n{email_text.strip()}\n\n"
        f"THE REQUESTS AS LABELLED (a guide; the email is what counts):\n{_items_block(items)}\n\n"
        + _asked_block(asked)
    )


def worker_prompt(paragraph: str, instruction: str, client_words: str, facts: list[str]) -> str:
    return (
        "JOB: worker\n"
        "Edit ONE paragraph of a client's witness statement. Make exactly the change described and every consequential "
        "change it needs inside this paragraph; keep every other word exactly as it is (spellings, double spaces, small "
        "words such as 'myself'). Use the client's own words as given, in first person past tense and the statement's date "
        "format. Add nothing else. Do not ask questions and do not refuse.\n"
        "Answer with the whole paragraph only, no number, no quotes, no comment.\n\n"
        + _RULES
        + "\nALL FACTS THE EMAILS ASSERT (for consistency):\n"
        + ("\n".join(f"- {f}" for f in facts) or "- (none listed)")
        + f"\n\nPARAGRAPH:\n{paragraph.strip()}\n\nTHE CHANGE:\n{instruction.strip()}\n\nTHE CLIENT'S WORDS:\n{client_words.strip()}\n"
    )


def restore_form(before: str, after: str) -> str:
    text = after
    if not re.search(r"(?<=[A-Za-z])'(?=[A-Za-z])", before):
        text = re.sub(r"(?<=[A-Za-z])'(?=[A-Za-z])", "’", text)
    if "  " in before:
        text = re.sub(r"(?<=[.!?])\s+(?=[A-Z\"“])", "  ", text)
    return text


def run_pointman(text_of: dict[int, str], email_text: str, items: list[dict[str, Any]], call: amend.CallModel, asked: Sequence[str] = ()) -> dict[str, Any]:
    try:
        data = amend._json(str(call(JOB_PLAN, ROLE_PLANNER, plan_prompt(text_of, email_text, items, asked)) or ""))
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except Exception as exc:
        raise amend.AmendError(f"the plan could not be read ({type(exc).__name__})") from exc
    facts = [str(f).strip() for f in (data.get("facts") or []) if str(f).strip()] if isinstance(data.get("facts"), list) else []
    dropped: list[str] = []
    merged: dict[int, tuple[str, str]] = {}
    deleting: set[int] = set()
    for row in data.get("assignments") or []:
        if not isinstance(row, dict) or not str(row.get("instruction") or "").strip():
            continue
        para = _int_or_none(row.get("para"))
        if para not in text_of:
            dropped.append(f"the plan named paragraph {row.get('para')}, which the statement does not have")
            continue
        i, w = merged.get(para, ("", ""))
        words = re.sub(r"\s+", " ", str(row.get("client_words") or "")).strip()
        merged[para] = ((i + " " + str(row["instruction"]).strip()).strip(), (w + " " + words).strip())
        if str(row.get("action") or "").strip().lower() == "delete":
            deleting.add(para)
    new_paragraphs = [
        {"text": amend._clean_answer(str(r["text"])), "client_words": re.sub(r"\s+", " ", str(r.get("client_words") or "")).strip()}
        for r in (data.get("new_paragraphs") or []) if isinstance(r, dict) and str(r.get("text") or "").strip()
    ]

    def work(para: int) -> str:
        instruction, words = merged[para]
        try:
            return amend._clean_answer(str(call(JOB_WORKER, ROLE_WORKER, worker_prompt(text_of[para], instruction, words, facts)) or ""))
        except Exception:
            return ""

    paras = sorted(set(merged) - deleting)
    answers = amend._parallel(work, paras)
    changes, failed = [], []
    for para, text in zip(paras, answers):
        if not text:
            failed.append({"para": para, "issue": "the change could not be made: " + merged[para][0], "client_words": merged[para][1]})
            continue
        text = restore_form(text_of[para], text)
        if amend.normalise(text) != amend.normalise(text_of[para]):
            changes.append({"para": para, "new_text": text, "facts": [merged[para][0]], "client_words": merged[para][1]})
    deletions = [{"para": p, "facts": [merged[p][0]], "client_words": merged[p][1]} for p in sorted(deleting)]
    return {
        "changes": changes, "deletions": deletions, "new_paragraphs": new_paragraphs, "failed": failed, "dropped": dropped,
        "log": [{"pass": 1, "facts": facts, "assignments": [[p, i] for p, (i, _w) in sorted(merged.items())], "deleted": sorted(deleting)}],
    }


def run(paragraphs: list[dict[str, Any]], email_text: str, items: list[dict[str, Any]], call: amend.CallModel, asked: Sequence[str] = ()) -> dict[str, Any]:
    return run_pointman({p["para"]: p["text"] for p in paragraphs}, email_text, items, call, asked)

