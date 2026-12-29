from __future__ import annotations

import dataclasses
import difflib
import re
from typing import Callable

HEADINGS = ("instructions", "advice", "action")
FIELD_OF = {"instructions": "instructions_received", "advice": "advice_given", "action": "action_agreed"}

_ABBREVIATIONS = frozenset({"mr", "mrs", "ms", "dr", "no", "st", "approx", "etc", "vs", "e.g", "i.e", "re", "ref", "tel", "inc", "ltd"})
_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def split_sentences(text: str) -> list[str]:
    pieces: list[str] = []
    for chunk in _SPLIT_RE.split(str(text or "")):
        chunk = chunk.strip()
        if not chunk:
            continue
        if pieces and _ends_in_abbreviation(pieces[-1]):
            pieces[-1] = f"{pieces[-1]} {chunk}"
        else:
            pieces.append(chunk)
    return pieces


def _ends_in_abbreviation(piece: str) -> bool:
    last = re.findall(r"[A-Za-z.]+", piece)
    return bool(last) and last[-1].rstrip(".").lower() in _ABBREVIATIONS


_CLOSED = frozenset("""a an the to of in on at and or but if is are was were be been being it its i we he she they her his him them
you your our their that this these those so as for with by from not no never nor cannot cant wont dont didnt doesnt isnt arent
wasnt werent hasnt havent hadnt couldnt wouldnt shouldnt without nothing none will would could should can may might must shall
had has have did do does done up out about then there who whom whose what which when where while why how also just yet than
into over after before again further my me us am mine ours yours hers theirs myself herself himself themselves ourselves
because since although though unless until whether however only all any some more most many much very too both each every
other another such same either neither one two three four five six seven eight nine ten once twice off down under between
through during against among per via upon within across now ever still already always often soon later today tomorrow
yesterday tonight yes ok okay please
hes shes theyre theyll theyd theyve weve wed youre youll youd youve itll thats theres whos whats ive im ill hed shed hell shell well""".split())


def _osa(a: str, b: str) -> int:
    rows = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        rows[i][0] = i
    for j in range(len(b) + 1):
        rows[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            rows[i][j] = min(rows[i - 1][j] + 1, rows[i][j - 1] + 1, rows[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                rows[i][j] = min(rows[i][j], rows[i - 2][j - 2] + 1)
    return rows[-1][-1]


def _tokens(text: str) -> list[str]:
    text = str(text or "").lower().replace("&", " and ")
    text = re.sub(r"(?<=[a-z])\.(?=[a-z])", "", text)
    text = re.sub(r"[\u2019'`]", "", text)
    text = re.sub(r"(?<=[a-z0-9])[=_](?=[a-z0-9])", "", text)
    return re.findall(r"[a-z0-9]+", text)


def _closed_fix(typed: str, corrected: str) -> bool:
    distance = _osa(typed, corrected)
    if len(corrected) >= 6:
        return len(typed) >= 3 and distance <= 2
    if len(corrected) >= 3:
        return distance <= 1
    return distance == 1 and sorted(typed) == sorted(corrected)


def _same_word(typed: str, corrected: str) -> bool:
    if typed == corrected:
        return True
    if any(c.isdigit() for c in typed + corrected):
        return False
    if typed in _CLOSED or corrected in _CLOSED:
        return typed not in _CLOSED and _closed_fix(typed, corrected)
    shortest = min(len(typed), len(corrected))
    return _osa(typed, corrected) <= (1 if shortest <= 5 else 2 if shortest <= 8 else 3)


def _regrouped(typed: list[str], corrected: list[str]) -> bool:
    joined = "".join(typed)
    return joined == "".join(corrected) and len(joined) >= 3 and not any(ch.isdigit() for ch in joined) and typed != corrected


ACRONYMS = frozenset("NMO OO CAO PSO SIO LAA DWP CPS DV IDVA ISVA IGVA GP NHS CMS UK DNA MIAM SOS PR DOB QR OK ID TV AM PM EU USA".split())


_WS_AFTER = re.compile(r"\b(?:the|her|his|their|our|my|a|client'?s|draft|signed|unsigned)\s+ws\b", re.IGNORECASE)


def _invented_acronyms(source: str, corrected: str) -> list[str]:
    typed_caps = {w.lower() for w in re.findall(r"\b[A-Z]{2,}\b", source)}
    if _WS_AFTER.search(source):
        typed_caps.add("ws")
    return [w for w in re.findall(r"\b[A-Z]{2,}\b", corrected) if w not in ACRONYMS and w.lower() not in typed_caps]


def sentence_violations(source: str, corrected: str) -> list[str]:
    s, c = _tokens(source), _tokens(corrected)
    inf = 10 ** 9
    dp = [[inf] * (len(c) + 1) for _ in range(len(s) + 1)]
    back: dict[tuple[int, int], tuple[int, int, str]] = {}
    dp[0][0] = 0

    def relax(i, j, cost, frm, how):
        if cost < dp[i][j]:
            dp[i][j] = cost
            back[(i, j)] = (*frm, how)

    for i in range(len(s) + 1):
        for j in range(len(c) + 1):
            here = dp[i][j]
            if here >= inf:
                continue
            if i < len(s) and j < len(c) and _same_word(s[i], c[j]):
                relax(i + 1, j + 1, here, (i, j), "match")
            for take_s in (1, 2, 3):
                for take_c in (1, 2, 3):
                    if take_s == take_c == 1 or i + take_s > len(s) or j + take_c > len(c):
                        continue
                    if _regrouped(s[i:i + take_s], c[j:j + take_c]):
                        relax(i + take_s, j + take_c, here, (i, j), "regroup")
            if i < len(s):
                relax(i + 1, j, here + 1, (i, j), "drop")
            if j < len(c):
                relax(i, j + 1, here + 1, (i, j), "add")
    i, j = len(s), len(c)
    missing: list[str] = []
    added: list[str] = []
    while (i, j) != (0, 0):
        pi, pj, how = back[(i, j)]
        if how == "drop":
            missing.append(s[pi])
        elif how == "add":
            added.append(c[pj])
        i, j = pi, pj
    missing.reverse()
    added.reverse()
    problems: list[str] = []
    if any(any(ch.isdigit() for ch in w) for w in missing + added):
        problems.append("a number, date, time or reference was changed, added or dropped")
    invented = _invented_acronyms(source, corrected)
    if invented:
        problems.append(f"a word was turned into an acronym: {invented[:4]}")
    if added:
        problems.append(f"words that are not the caseworker's: {added[:6]}")
    if missing:
        problems.append(f"the caseworker's words that are missing: {missing[:6]}")
    return problems


def tidy_sentence(text: str) -> str:
    text = " ".join(str(text or "").split())
    if not text:
        return text
    first = text.split(" ", 1)[0]
    if text[0].islower() and "@" not in first and "/" not in first and "." not in first.rstrip("."):
        text = text[0].upper() + text[1:]
    if text[-1] not in ".!?:;":
        text += "."
    return text


PROMPT = """You are proofreading a family-law solicitor's attendance note. The caseworker wrote it themselves, as the \
numbered sentences below. For each sentence, return the same sentence with its spelling, punctuation and grammar \
corrected, and say which heading it belongs under.

Rules, all absolute:
- Do not add, remove, summarise, shorten, merge, soften, strengthen or reinterpret anything. Every fact, name, number, \
reference, date and time stays, in the caseworker's own words.
- The note is written in telegraphic style with the subject left out ("Told her will chase", "Wants update on NMO"). \
That is the caseworker's style, not an error: keep it, and never add "I", "we", "she", "he" or any other word to supply \
a missing subject, article or verb. Change a word only to fix a spelling mistake; fix grammar only by changing a \
word's form or the punctuation. Start each sentence with a capital letter and end it with a full stop.
- If a word is clearly a misspelling of one obvious word, correct it. If there is any doubt, keep it exactly as typed. \
Put back a missing apostrophe ("cant" -> "can't", "dont" -> "don't", "shes" -> "she's") and fix an obvious missing or \
doubled letter ("ould" -> "would"). Never swap a word for another ("when" stays "when"). Keep every abbreviation as typed ("R", "SOS", "WS"), and never turn a lower-case word into capitals, except the order names \
NMO, OO, CAO, PSO and SIO and an abbreviation the note already writes in capitals elsewhere. Do not change \
numerals to words or words to numerals. Write "&" as "and".
- Each numbered line is its own item, even when it stops mid-sentence (pasted text): never move words from one line to \
another, and never leave a line out.
- Leave informal or non-standard phrasing alone ("in regards to", "reply back"): correct only plain errors.
- A sentence that is very long and runs several statements together may be returned as two or more items with the same \
"n", each a part of the original in order, split at a comma or "and". Never repeat words, and never leave any out.

Headings:
- "instructions": what the other person said, asked, wanted, reported or did; every fact about the case or the \
contact; and what the caseworker did or tried to do ("Called the court", "Trying to speak to client", "Posted order"). \
The default: when unsure, use it.
- "advice": only what the caseworker said, told, advised, explained or did *for the other person* in answer to what \
they raised ("told her", "advised", "explained", "asked her to", "confirmed she could", "sent it back signed"). A sentence that carries on what the caseworker was telling the other \
person ("additionally, counsel will contact her", "also ...") stays with advice.
- "action": only a sentence that states a next step still to happen ("to be sent", "will call back", "to call the court \
tomorrow"), in the note's own words, that is not something the caseworker told the other person. Something already \
done or reported is never "action", and nor is anything the other person did, wanted or asked. Most notes have none: use it rarely.

To-do: a to-do is a sentence that looks forward: it says something will be, must be, is to be or needs to be done, \
or that someone was told or asked to do something ("will chase up with court", "told her to send email", "asked that we \
email her"). Mark each such sentence with its number and who has to do it ("us" for the firm, "client", or the person as \
the note names them). A sentence about what someone wanted, asked about, has, did, tried or said is not a to-do. Use only \
the sentence numbers: never write a task yourself.

Write the word ANSWER on a line of its own, then the lines below, then the word END on a line of its own. Put no \
commentary, checking or notes anywhere. One line per item, in this form, using the sentence number, the heading and the \
corrected sentence:
<n> | <heading> | <corrected sentence>
then one line per to-do, in this form:
TODO <n> | <who>
{facts}
The caseworker's sentences:
{numbered}"""


ATTENTION = """
Attention: also list, one line each as "ATTENTION <n> | <reason in a few words>", the sentences a solicitor should \
look at before the statement is filed because of how they read: the writer blaming or running themselves down, abusive \
or inflammatory words about someone, a legal conclusion or a guess stated as fact, or a sentence that contradicts another. \
Never change those sentences: only point at them. Most statements have a few; do not mark a sentence just because it is \
distressing.
"""


def build_prompt(sentences: list[str], facts: list[str] | None = None, retry: dict[int, list[str]] | None = None, attention: bool = False) -> str:
    numbered = "\n".join(f"{i}. {s}" for i, s in enumerate(sentences, 1))
    facts_text = ("\nFacts confirmed during the contact (leave them as written, do not repeat them):\n" + "\n".join(f"- {f}" for f in facts) + "\n") if facts else ""
    prompt = PROMPT.format(facts=facts_text, numbered=numbered)
    if attention:
        prompt = prompt.replace("\n" + (facts_text or ""), ATTENTION + "\n" + (facts_text or ""), 1) if facts_text else prompt.replace("\nThe caseworker's sentences:", ATTENTION + "\nThe caseworker's sentences:", 1)
    if retry:
        prompt += ("\n\nYour previous reply was rejected for the sentences below. Reply again with items for these sentences only "
                   "(the others are settled), correcting only these faults:\n" + "\n".join(f"- sentence {n}: {'; '.join(why)}" for n, why in sorted(retry.items())))
    return prompt


@dataclasses.dataclass
class Item:
    n: int
    text: str
    heading: str
    as_typed: bool = False


@dataclasses.dataclass
class Todo:
    n: int
    who: str
    text: str


@dataclasses.dataclass
class Proofread:
    items: list[Item]
    todos: list[Todo]
    flags: list[str]
    attention: list[tuple[int, str]] = dataclasses.field(default_factory=list)
    replies: list[str] = dataclasses.field(default_factory=list)

    def fields(self) -> dict[str, str]:
        out = {field: [] for field in FIELD_OF.values()}
        for item in self.items:
            out[FIELD_OF[item.heading]].append(item.text)
        return {field: " ".join(parts) for field, parts in out.items()}


_ITEM_RE = re.compile(r"^\s*(\d+)\s*[.|:]?\s*\|\s*([A-Za-z]+)\s*\|\s*(\S.*?)\s*$")
_TODO_RE = re.compile(r"^\s*TODO\s+(\d+)\s*\|\s*(.*?)\s*$", re.I)
_ATTENTION_RE = re.compile(r"^\s*ATTENTION\s+(\d+)\s*\|\s*(.*?)\s*$", re.I)


def _parse(raw: str, count: int) -> tuple[dict[int, list[dict]], dict[int, str]]:
    lines = str(raw or "").splitlines()
    marks = [i for i, line in enumerate(lines) if line.strip().strip("*#: ").upper() == "ANSWER"]
    if marks:
        lines = lines[marks[-1] + 1:]
        for i, line in enumerate(lines):
            if line.strip().strip("*#: ").upper() == "END":
                lines = lines[:i]
                break
    passes: list[tuple[dict[int, list[dict]], dict[int, str]]] = [({}, {})]
    last_n = 0
    talked = False
    for line in lines:
        todo = _TODO_RE.match(line)
        if todo:
            if 1 <= int(todo.group(1)) <= count:
                passes[-1][1][int(todo.group(1))] = " ".join(todo.group(2).split())[:40]
            continue
        item = _ITEM_RE.match(line)
        if not item or not 1 <= int(item.group(1)) <= count:
            talked = talked or (bool(line.strip()) and last_n > 0)
            continue
        n = int(item.group(1))
        if n < last_n or (talked and n <= last_n):
            passes.append(({}, {}))
        talked = False
        last_n = n
        heading = item.group(2).strip().lower()
        if item.group(3).strip("()[]. ").lower() in {"none", "n/a", "nil"}:
            continue
        passes[-1][0].setdefault(n, []).append(
            {"text": " ".join(item.group(3).split()), "heading": heading if heading in HEADINGS else "instructions"})
    best = max(passes, key=lambda p: (len(p[0]), passes.index(p)))
    if not best[0]:
        raise ValueError("the reply holds no items")
    return best


def _attention(raw: str, count: int) -> dict[int, str]:
    out: dict[int, str] = {}
    for line in str(raw or "").splitlines():
        match = _ATTENTION_RE.match(line)
        if match and 1 <= int(match.group(1)) <= count and match.group(2):
            out[int(match.group(1))] = " ".join(match.group(2).split())[:80]
    return out


def proofread(sentences: list[str], ask: Callable[[str], str], facts: list[str] | None = None, tries: int = 2,
              attention: bool = False) -> Proofread:
    good: dict[int, list[dict]] = {}
    retry: dict[int, list[str]] = {}
    todo_marks: dict[int, str] = {}
    pending = set(range(1, len(sentences) + 1))
    replies: list[str] = []
    heading_of: dict[int, str] = {}
    looked_at: dict[int, str] = {}
    for attempt in range(tries):
        if not pending:
            break
        try:
            replies.append(ask(build_prompt(sentences, facts, retry or None, attention=attention and not retry)))
            looked_at.update(_attention(replies[-1], len(sentences)))
            by_n, marks = _parse(replies[-1], len(sentences))
        except ValueError as exc:
            retry = {n: [f"the reply could not be read ({exc})"] for n in pending}
            continue
        todo_marks.update(marks)
        for n, parts in by_n.items():
            heading_of[n] = parts[0]["heading"]
        retry = {}
        for n in sorted(pending):
            parts = by_n.get(n)
            if not parts:
                retry[n] = ["the sentence was left out"]
                continue
            problems = sentence_violations(sentences[n - 1], " ".join(p["text"] for p in parts))
            if problems:
                retry[n] = problems
            else:
                good[n] = parts
        pending = set(retry)
    items: list[Item] = []
    flags: list[str] = []
    for n, source in enumerate(sentences, 1):
        if n in good:
            items += [Item(n, tidy_sentence(p["text"]), p["heading"]) for p in good[n]]
        else:
            items.append(Item(n, source, heading_of.get(n, "instructions"), as_typed=True))
            flags.append(f"sentence {n} kept as typed: {'; '.join(retry.get(n, ['no reply']))}")
    todos = [Todo(n, who, " ".join(i.text for i in items if i.n == n)) for n, who in sorted(todo_marks.items()) if 1 <= n <= len(sentences)]
    return Proofread(items, todos, flags, sorted(looked_at.items()), replies)
