#!/usr/bin/env python3
"Backfill a blank client sex on open matters, from the best evidence held, through the audited edit path."
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

NAME_ROLES = ("sex_guess", "sex_guess_second")
STATEMENT_ROLE = "matter_facts"
NAME_PROMPT = (
    'The given name(s) {n} belong to a real person whose sex is recorded as either Female or Male. Make your best '
    "statistical guess. Answer with exactly one word: Female or Male."
)
STATEMENT_PROMPT = (
    "Below is a witness statement written in the first person by a client of a family law firm. Does the text itself "
    "show the author's own sex, for example the author calling themself a mother, a father, a woman or a man, or a "
    "title or pronoun used of the author by someone else? Do not guess from the name. A partner's or the other "
    "party's pronouns say nothing about the author. A maiden name, or \"née\", shows a woman. Reply with JSON only: "
    '{{"sex": "Female" | "Male" | "", "quote": "the exact words from the text that show it"}}. '
    'Use "" with an empty quote when the text does not show it.\n\nSTATEMENT:\n{text}'
)
RESPONDENT_PROMPT = (
    "Below is a witness statement by a client of a family law firm. It names the other party, {who}. Does the text "
    "show that person's sex, by the pronouns (he, him, she, her) or words (ex-husband, ex-wife, father of, mother of, "
    "boyfriend, girlfriend) used of THAT person? Do not guess from a name. Reply with JSON only: "
    '{{"sex": "Female" | "Male" | "", "quote": "the exact words from the text that show it"}}. '
    'Use "" with an empty quote when the text does not show it.\n\nSTATEMENT:\n{text}'
)
STATEMENT_CHARS = 12000


def word(text: Any) -> str:
    "``Female`` or ``Male`` from a model's one-word answer; anything else (a hedge, a refusal, empty) is ``\"\"``."
    t = str(text or "").strip().strip(".\"' \n").lower()
    return {"female": "Female", "male": "Male"}.get(t, "")


_TITLE_SEX = {"mrs": "Female", "ms": "Female", "miss": "Female", "mother": "Female", "mr": "Male", "father": "Male"}


def title_sex(full: Any) -> str:
    "``Female`` or ``Male`` from a bracketed title or role in the record's name, as in ``Jane Doe (Miss)``."
    import re

    found = {_TITLE_SEX[w.lower()] for w in re.findall(r"\(\s*(Mrs|Ms|Miss|Mother|Mr|Father)\s*\)", str(full or ""), re.I)}
    return next(iter(found)) if len(found) == 1 else ""


def maiden_sex(alias: Any) -> str:
    "``Female`` when an Alias says née or maiden; a married name is not otherwise a sign of anything."
    import re

    return "Female" if re.search(r"\b(n[ée]e|maiden)\b", str(alias or ""), re.I) else ""


def decide(*, id_sex: str = "", title: str = "", statement_sex: str = "", name_answers: tuple[str, ...] = (),
           prior: str = "Female") -> dict[str, str]:
    "The sex to record and the evidence behind it. Pure: every input is already read and checked. ``prior`` is what"
    if id_sex in ("Female", "Male"):
        return {"sex": id_sex, "source": "id"}
    if title in ("Female", "Male"):
        return {"sex": title, "source": "title"}
    if statement_sex in ("Female", "Male"):
        return {"sex": statement_sex, "source": "statement"}
    answers = {a for a in name_answers if a in ("Female", "Male")}
    if len(name_answers) >= 2 and len(answers) == 1 and all(a in answers for a in name_answers):
        return {"sex": next(iter(answers)), "source": "name"}
    return {"sex": prior, "source": "name-prior" if prior else "unsettled"}


NOT_A_PERSON = frozenset({"legal", "test", "unknown"})


def first_name(full: Any) -> str:
    "The given name for a guess: the first word (a hyphen also ends it), letters only, at least three of them. Two"
    import re

    first = re.split(r"[\s-]+", str(full or "").strip())[0]
    return first if first.isalpha() and len(first) >= 3 and first.lower() not in NOT_A_PERSON else ""


def given_names(first: Any, middle: Any = "", alias: Any = "", full: Any = "") -> str:
    "The quoted given names to guess from, no surname: the first name (else the record name's first word), the"
    words = [first_name(first or full)] + [first_name(w) for w in str(middle or "").split()] + [first_name(alias)]
    seen: list[str] = []
    for w in words:
        if w and w.lower() not in (x.lower() for x in seen):
            seen.append(w)
    return ", ".join(f'"{w}"' for w in seen[:4])


def name_answers(given: str, ask: Callable[[str, str], str]) -> tuple[str, ...]:
    "One forced-choice answer per model, from the given name alone; a failed call is ``\"\"``."
    if not given:
        return tuple("" for _ in NAME_ROLES)
    out = []
    for role in NAME_ROLES:
        try:
            out.append(word(ask(role, NAME_PROMPT.format(n=given))))
        except Exception:
            out.append("")
    return tuple(out)


def statement_sex(text: str, ask: Callable[[str, str], str], *, about: str = "") -> str:
    "The author's sex (or, with ``about``, that named other party's) only when the model's quote is really in the"
    from matter_fact_extraction import quote_in

    if not str(text or "").strip():
        return ""
    try:
        prompt = (RESPONDENT_PROMPT.format(who=about, text=text[:STATEMENT_CHARS]) if about
                  else STATEMENT_PROMPT.format(text=text[:STATEMENT_CHARS]))
        raw = ask(STATEMENT_ROLE, prompt)
        data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
    except Exception:
        return ""
    value = word(data.get("sex"))
    return value if value and quote_in(data.get("quote"), text) else ""


def _ask(role: str, prompt: str) -> str:
    import model_backend as mb

    result = mb.run_model(role, prompt, backend="openrouter", fallbacks=[], max_tokens=400, timeout=90, telemetry=False)
    return result.text if result.ok else ""


def _rows(cur: Any) -> list[dict[str, Any]]:
    cols = [d[0] for d in cur.description]
    return [dict(r) if isinstance(r, dict) else dict(zip(cols, r)) for r in cur.fetchall()]


def candidates(matter_ids: list[str] | None = None, *, role: str = "client", include_concluded: bool = False,
               include_filled: bool = False) -> list[dict[str, Any]]:
    "The people to decide for, one dict each: ``matter_id``, ``name`` (the record's name), ``first``, ``middle``,"
    import clientdb_sql

    named = bool(matter_ids)
    blank = "" if include_filled and named else "AND ({col} IS NULL OR {col} = '') "
    closed = "" if include_concluded or named else "AND m.closed_at IS NULL "
    if role == "respondent":
        sql = ("SELECT m.matter_id, mp.matter_party_id AS party_id, mp.display_name AS name, mp.name_first AS first, "
               "mp.name_middle AS middle, mp.aka_name AS alias FROM matter_parties mp JOIN matters m ON m.matter_id = mp.matter_id "
               "WHERE lower(mp.role) = 'respondent' " + closed + blank.format(col="mp.sex") + "ORDER BY m.matter_id, mp.matter_party_id")
    else:
        sql = ("SELECT m.matter_id, p.canonical_name AS name, p.name_first AS first, p.name_middle AS middle, "
               "(SELECT a.aka_name FROM matter_parties a WHERE a.matter_id = m.matter_id AND lower(a.role) = 'applicant' "
               "ORDER BY a.matter_party_id LIMIT 1) AS alias "
               "FROM matters m JOIN people p ON p.person_id = m.primary_person_id WHERE 1 = 1 " + closed
               + blank.format(col="p.sex") + "ORDER BY m.matter_id")
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(sql)
        rows = _rows(cur)
    wanted = {str(m) for m in matter_ids or []}
    return [{**r, "matter_id": str(r["matter_id"]), "party_id": str(r.get("party_id") or "")}
            for r in rows if not wanted or str(r["matter_id"]) in wanted]


def papers_evidence(matter_id: str) -> tuple[str, str]:
    "``(id_sex, statement_text)`` from the matter's papers; ``(\"\", \"\")`` when none can be read."
    import matter_fact_extraction as mfe
    from onboarding import pipeline as intake_pipeline

    sources = mfe.discover_sources(intake_pipeline.load_context(matter_id))
    wanted = {k: v for k, v in sources.items() if k in (mfe.SOURCE_ID, mfe.SOURCE_STATEMENT)}
    if not wanted:
        return "", ""
    texts, _ = mfe.read_papers(wanted)
    id_text = texts.get(mfe.SOURCE_ID, "")
    return mfe.sex_label_value(id_text).capitalize(), texts.get(mfe.SOURCE_STATEMENT, "")


def _write_respondent(row: dict[str, Any], sex: str, by: str, note: str) -> dict[str, Any]:
    "Write a respondent's sex through ``plan_party`` / ``apply_party``, only when nothing but sex would change."
    from agwu import correct

    plan = correct.plan_party(row["matter_id"], row["party_id"], {"sex": sex})
    extra = sorted(set(plan["changes"]) - {"sex", "sex_other"})
    if extra:
        return {"skipped": f"the write would also change {extra}"}
    correct.apply_party(plan, by, note)
    return {"written": True}


def run(matter_ids: list[str] | None, *, apply: bool, by: str, limit: int = 0, redo: bool = False,
        role: str = "client", include_concluded: bool = False, read_papers: bool = True,
        include_billed: bool = False) -> list[dict[str, Any]]:
    import clientdb_sql
    from onboarding.pipeline import billed
    from vergil import client_edits

    report = []
    respondent = role == "respondent"
    papers: dict[str, tuple[str, str]] = {}
    for row in candidates(matter_ids, role=role, include_concluded=include_concluded, include_filled=redo)[: limit or None]:
        mid = row["matter_id"]
        out = {k: row[k] for k in ("matter_id", "name", "party_id") if row.get(k)}
        is_billed, why = billed.is_billed(mid)
        if is_billed and not include_billed:
            report.append({**out, "skipped": why})
            continue
        if not respondent and not redo and str(clientdb_sql.get_editable_field(mid, "sex") or "").strip():
            report.append({**out, "skipped": "a value is already recorded"})
            continue
        if mid not in papers and not read_papers:
            papers[mid] = ("", "")
        if mid not in papers:
            try:
                papers[mid] = papers_evidence(mid)
            except Exception as exc:
                papers[mid] = ("", "")
                out["papers"] = f"not read ({type(exc).__name__})"
        id_sex, text = papers[mid]
        id_sex = "" if respondent else id_sex
        ti = "Female" if maiden_sex(row.get("alias")) and not respondent else title_sex(row["name"])
        st = "" if (id_sex or ti) else statement_sex(text, _ask, about=row["name"] if respondent else "")
        given = given_names(row.get("first"), row.get("middle"), row.get("alias"), row["name"])
        names = () if (id_sex or ti or st) else name_answers(given, _ask)
        verdict = decide(id_sex=id_sex, title=ti, statement_sex=st, name_answers=names, prior="" if respondent else "Female")
        entry = {**out, **verdict, "name_answers": list(names)}
        if apply and verdict["sex"]:
            note = f"Backfilled by inference), evidence: {verdict['source']}."
            if respondent:
                entry.update(_write_respondent(row, verdict["sex"], by, note))
            else:
                client_edits.record_edit(matter_id=mid, field_name="sex", new_value=verdict["sex"], edited_by=by, note=note)
                entry["written"] = True
        report.append(entry)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--matter-id", action="append", default=[])
    parser.add_argument("--role", choices=("client", "respondent"), default="client")
    parser.add_argument("--include-concluded", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--redo", action="store_true", help="with --matter-id: also matters that already hold a value (re-decide it)")
    parser.add_argument("--include-billed", action="store_true", help="also billed matters: sex is a record field, not a file")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--by", default="")
    args = parser.parse_args(argv)
    if args.apply and not args.by.strip():
        parser.error("--apply needs --by (who is recorded in the edit history)")
    for entry in run(args.matter_id or None, apply=args.apply, by=args.by, limit=args.limit, redo=args.redo,
                     role=args.role, include_concluded=args.include_concluded, include_billed=args.include_billed):
        print(json.dumps(entry))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
