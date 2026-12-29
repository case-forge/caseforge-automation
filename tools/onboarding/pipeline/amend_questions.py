from __future__ import annotations

import re
from typing import Any

from onboarding.pipeline import amend

JOB_QUESTIONS, ROLE_QUESTIONER = "questions", "questioner"
MAX_QUESTIONS = 3
QUESTION_MAX_CHARS = 400
SAME_QUESTION = 0.6


def statement_after(review: dict[str, Any]) -> dict[int, str]:
    text_of = {int(k): str(v) for k, v in (review.get("before") or {}).items()}
    last = max(text_of, default=0)
    for row in review.get("paragraphs") or []:
        para = row.get("para")
        if para is None:
            if str(row.get("after") or "").strip():
                last += 1
                text_of[last] = str(row["after"])
        elif row.get("delete"):
            text_of.pop(int(para), None)
        elif int(para) in text_of:
            text_of[int(para)] = str(row.get("after") or "")
    return text_of


def questions_prompt(text_of: dict[int, str], email_text: str, earlier: list[str], changed: list[str] | None = None) -> str:
    numbered = "\n".join(f"[{n}] {t}" for n, t in sorted(text_of.items()))
    asked = "\n".join(f"- {q}" for q in earlier) or "- (none)"
    changed_block = "\n".join(f"- {t}" for t in (changed or [])) or "- (none)"
    return (
        "JOB: questions\n"
        "You help a family-law solicitor's assistant check a client's draft witness statement before the client approves it. "
        "Look only for two statements in the statement that cannot both be true: a different date, place, person present or "
        "number for the same thing, where at least one of them is in a paragraph this round changed or added (or the client's "
        "latest email now makes a paragraph inconsistent). Nothing else is worth asking: not detail the court might like, not "
        "what is unclear, not what is merely thin.\n\n"
        "RULES:\n"
        "1. Ask a question only when you can quote BOTH statements that clash. If you cannot, ask nothing: an empty list is the "
        f"normal answer and is always allowed (never more than {MAX_QUESTIONS}).\n"
        "2. Each question is addressed to the client, short, plain and polite, one point only (for example: \"In one place "
        "you say X and in another Y: which is right?\"). No legal terms, no legal advice, no suggestion of what to say, no "
        "comment on how strong the case is.\n"
        "3. The client's latest email is fact: do not question what it states, only what it leaves inconsistent.\n"
        "4. Each question carries \"quote\" (a short exact quotation, under 25 words, from a CHANGED paragraph) and "
        "\"clashes_with\" (a short exact quotation from elsewhere in the statement that cannot be true as well). A question "
        "without two real quotations is discarded.\n"
        "5. Do not repeat a question already asked. British English.\n"
        "6. Ask ONLY about the CHANGED PARAGRAPHS below (what this round changed or added), or about a clash between one of them "
        "and the rest of the statement. Never ask about something that was already in the statement and that this round does not touch. "
        "An empty list is the normal, best answer when nothing is wrong: do not look for problems.\n\n"
        'Answer with JSON only: {"questions": [{"question": "...", "quote": "exact words from a changed paragraph", "clashes_with": "exact words that clash"}]}\n\n'
        f"CHANGED PARAGRAPHS:\n{changed_block}\n\nTHE STATEMENT:\n{numbered}\n\nTHE CLIENT'S LATEST EMAIL:\n{email_text.strip() or '(none)'}\n\nQUESTIONS ALREADY ASKED:\n{asked}\n"
    )


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", amend.normalise(text)).strip()


def read_questions(answer: str, text_of: dict[int, str], earlier: list[str], only_in: list[str] | None = None) -> list[dict[str, str]]:
    try:
        data = amend._json(answer)
    except Exception:
        return []
    rows = data.get("questions") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    statement = _squash(" ".join(text_of.values()))
    allowed = None if only_in is None else _squash(" ".join(only_in))
    kept: list[dict[str, str]] = []
    seen = [q for q in earlier if q]
    for row in rows:
        if not isinstance(row, dict):
            continue
        question = re.sub(r"\s+", " ", str(row.get("question") or "")).strip()
        quote = re.sub(r"\s+", " ", str(row.get("quote") or "")).strip()
        clash = re.sub(r"\s+", " ", str(row.get("clashes_with") or "")).strip()
        if not question or len(question) > QUESTION_MAX_CHARS or not quote or _squash(quote) not in statement:
            continue
        if not clash or _squash(clash) not in statement or _squash(clash) == _squash(quote):
            continue
        if allowed is not None and _squash(quote) not in allowed:
            continue
        if any(amend.similarity(question, q) >= SAME_QUESTION for q in seen):
            continue
        seen.append(question)
        kept.append({"id": f"q{len(kept) + 1}", "question": question, "quote": quote, "clashes_with": clash})
        if len(kept) >= MAX_QUESTIONS:
            break
    return kept


def generate(review: dict[str, Any], email_text: str, earlier_questions: list[str], call: amend.CallModel) -> list[dict[str, str]]:
    text_of = statement_after(review)
    if not text_of:
        return []
    changed = [str(p.get("after") or "").strip() for p in review.get("paragraphs") or [] if not p.get("delete") and str(p.get("after") or "").strip()]
    if not changed:
        return []
    try:
        answer = str(call(JOB_QUESTIONS, ROLE_QUESTIONER, questions_prompt(text_of, email_text, earlier_questions, changed)) or "")
    except Exception:
        return []
    return read_questions(answer, text_of, earlier_questions, only_in=changed)


def clean_final(texts: list[Any] | None) -> list[str]:
    out = []
    for t in texts or []:
        q = re.sub(r"\s+", " ", str(t or "")).strip()
        if q and len(q) <= QUESTION_MAX_CHARS * 2:
            out.append(q)
    return out[:8]
