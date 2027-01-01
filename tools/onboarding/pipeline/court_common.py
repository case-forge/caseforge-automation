from __future__ import annotations

import base64
import contextlib
import datetime as dt
import html
import json
import re
import tempfile
import urllib.error
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any, Iterable

from documents import soft_form_names as soft_form_names_module
from documents.pdf_signature import pdf_is_signed
import order_codes as order_codes_module
from onboarding.pipeline import REPO_ROOT_DIR, Context, given_facts, step_ref
import firm_pack

TEMPLATES_DIR = firm_pack.path("templates", "Email Templates")
from graph_mail_safe_ops import DRAFT_CATEGORIES
NMO_CAO_BOOK = "Clients - NMO-CAO"
GUARD_REFUSED = (
    "The Graph guard refused this save: this client's folder is set read-only on the assignment board "
    "(By folder), or the step needed a delete or move, which needs the owner's approval. Nothing was made: "
    "turn the switch off or do this step by hand."
)
AMEND_LOCKED = (
    "This client's folder is set read-only on the assignment board (By folder: {locked}), and an amendment "
    "round replaces WS.SURNAME.docx. Nothing was started: turn the switch off or make the amendment by hand."
)
FAMILY_ORDERS = ("NMO", "OO")
CHILDREN_ORDERS = ("PSO", "CAO", "SIO")
ORDER_NAMES = {
    "NMO": "Non-Molestation Order",
    "OO": "Occupation Order",
    "PSO": "Prohibited Steps Order",
    "CAO": "Child Arrangements Order",
    "SIO": "Specific Issue Order",
}
DRAFT_ORDER_CODES = ("NMO", "OO", "PSO")


def order_codes(ctx: Context) -> list[str]:
    given = given_facts.current()
    if given:
        return list(given.orders)
    return list(order_result(ctx).codes)


def order_result(ctx: Context) -> "order_codes_module.OrderResult":
    resolved = ctx.order_info
    reading = resolved.reading
    if resolved.codes == reading.codes:
        return reading
    return order_codes_module.OrderResult(
        codes=tuple(c for c in order_codes_module.CODE_ORDER if c in resolved.codes),
        unrecognised=reading.unrecognised, empty=False, fl401_form=reading.fl401_form, children_form=reading.children_form,
    )


def needs_fl401(codes: Iterable[str]) -> bool:
    return any(c in FAMILY_ORDERS for c in codes)


def needs_c100(codes: Iterable[str]) -> bool:
    return any(c in CHILDREN_ORDERS for c in codes)


def locked_folder(ctx: Context) -> str:
    try:
        import folder_locks

        return folder_locks.blocked_by(ctx.folder_path)
    except Exception:
        return ""




def prelim_path(ctx: Context) -> str:
    from onboarding.pipeline import step_statement

    return step_statement.prelim_path(ctx)


def signed_ws_name(ctx: Context) -> str:
    return f"WS.{ctx.surname}.pdf"


def draft_order_names(ctx: Context, codes: Iterable[str]) -> list[str]:
    return [soft_form_names_module.draft_order_name(c, ctx.surname) for c in codes if c in DRAFT_ORDER_CODES]


def form_pairs(ctx: Context, codes: Iterable[str]) -> list[tuple[str, str]]:
    return form_pair_names(ctx.surname, codes)


def form_pair_names(surname: str, codes: Iterable[str]) -> list[tuple[str, str]]:
    codes = list(codes)
    out = []
    if needs_fl401(codes):
        out.append((soft_form_name("FL401", surname), f"FL401.{surname}.pdf"))
    if needs_c100(codes):
        out += [(soft_form_name("C100", surname), f"C100.{surname}.pdf"), (soft_form_name("C1A", surname), f"C1A.{surname}.pdf")]
    return out


def soft_form_name(form: str, surname: str, *, portal_only: bool = False) -> str:
    return soft_form_names_module.soft_name(form, surname, portal_only=portal_only)


def soft_name_aliases(name: str) -> tuple[str, ...]:
    order = soft_form_names_module.parse_draft_order_name(name)
    if order:
        return soft_form_names_module.draft_order_aliases(*order)
    parsed = soft_form_names_module.parse_soft_name(name)
    if not parsed:
        return (name.lower(),)
    return soft_form_names_module.soft_name_aliases(*parsed)


def soft_on_file(names: Iterable[str], soft: str) -> bool:
    return any(alias in names for alias in soft_name_aliases(soft))


def soft_form_names(ctx: Context, codes: Iterable[str]) -> list[str]:
    return [soft for soft, _final in form_pairs(ctx, codes)]


def final_form_names(ctx: Context, codes: Iterable[str]) -> list[str]:
    return [final for _soft, final in form_pairs(ctx, codes)]


def soft_forms_wanted(ctx: Context, codes: Iterable[str]) -> list[str]:
    return [soft for soft, final in form_pairs(ctx, codes) if not find_file(ctx, form_paths(ctx), final)]


_NOTICE_RE = re.compile(r"notice", re.I)
_ACTING_RE = re.compile(r"acting", re.I)
_C8_RE = re.compile(r"(?i:(?<![a-z0-9])c8(?!\d))|(?<=[A-Za-z])C8(?![0-9a-z])")


def is_notice(name: str) -> bool:
    return bool(_NOTICE_RE.search(name) and _ACTING_RE.search(name))


_CONFIDENTIAL_DETAILS_RE = re.compile(r"(?i)confidential[\s_-]*(?:contact[\s_-]*)?details")


def is_c8(name: str) -> bool:
    return bool(_C8_RE.search(name) or _CONFIDENTIAL_DETAILS_RE.search(name))




def listing(ctx: Context, path: str) -> list[dict[str, Any]] | None:
    from onboarding.pipeline import step_statement

    return step_statement._list(ctx, path)


def folder_names(ctx: Context) -> list[str]:
    return [str(i.get("name") or "") for i in (listing(ctx, ctx.folder_path) or []) if "folder" in i]


def kind_of(name: str, surname: str | None = None):
    import graph_files

    return graph_files.folder_kind(name, surname)


def files_in(ctx: Context, path: str) -> list[str]:
    return [str(i.get("name") or "") for i in (listing(ctx, path) or []) if "file" in i]


_YEAR_FIRST_TOKEN = re.compile(r"(?<![\d.])(\d{2})\.(\d{1,2})\.(\d{1,2})(?!\d)(?!\.\d)")


def finished_name_aliases(name: str) -> tuple[str, ...]:
    low = name.lower()
    match = re.fullmatch(r"(fl401|c100|c1a)[.-](.+)\.pdf", low)
    spellings = (low, f"{match.group(1)}.{match.group(2)}.pdf", f"{match.group(1)}-{match.group(2)}.pdf") if match else (low,)
    ws = re.fullmatch(r"ws\.(.+)\.pdf", low)
    if ws:
        spellings += tuple(f"ws.{ws.group(1)}-documenso{'' if n == 1 else f'-{n}'}.pdf" for n in range(1, 10))
        spellings += (f"ws-{ws.group(1)}.pdf", f"ws(signed).{ws.group(1)}.pdf")
    padded = tuple(dict.fromkeys(_YEAR_FIRST_TOKEN.sub(lambda m: f"{m.group(1)}.{int(m.group(2)):02d}.{int(m.group(3)):02d}", s) for s in spellings))
    return tuple(dict.fromkeys(spellings + padded))


def find_file(ctx: Context, paths: Iterable[str], name: str) -> str:
    wanted = set(finished_name_aliases(name)) | set(soft_name_aliases(name))
    for path in paths:
        for item in listing(ctx, path) or []:
            if "file" in item and str(item.get("name") or "").lower() in wanted:
                return f"{path}/{item['name']}"
    return ""


def item_url(ctx: Context, folder: str, name: str) -> str:
    for item in listing(ctx, folder) or []:
        if str(item.get("name") or "").lower() == str(name or "").lower():
            return str(item.get("webUrl") or "")
    return ""


def path_link(ctx: Context, path: str, label: str = "") -> dict[str, str] | None:
    folder, _, name = str(path or "").rpartition("/")
    url = item_url(ctx, folder, name) if folder and name else ""
    return {"label": label or f"Open {name}", "url": url} if url else None


def court_in_a_sentence(name: Any) -> str:
    text = " ".join(str(name or "").split())
    return f"the {text[4:] if text.lower().startswith('the ') else text}" if re.match(r"(?:the )?(?:family|county|crown|high|central family) court\b", text, re.I) else text


def made_link(ctx: Context, path: str, label: str) -> None:
    from onboarding.pipeline import note_link

    try:
        import graph_files

        note_link(ctx, label, graph_files.short_link_for_path(path, access_token=ctx.token()))
    except Exception:
        pass


_STEP_FOLDERS: dict[str, tuple[str, ...]] = {
    "folder": ("preliminary_docs",),
    "statement": ("preliminary_docs", "clients_docs"),
    "email": ("preliminary_docs",),
    "ws_sign": ("preliminary_docs",),
    "court_pack": ("preliminary_docs", "clients_docs"),
    "court_email": ("preliminary_docs",),
    "court_reply": ("court_orders",),
    "serve": ("court_orders",),
    "serve_other": ("court_orders",),
    "sos_received": ("court_orders",),
    "sos_to_court": ("court_orders",),
    "ccl": ("clients_docs", "lexcel_docs"),
    "brief": ("correspondence_counsel",),
}
_STEP_FILES: dict[str, tuple[str, ...]] = {
    "mid_letter": ("client care letter - court outcome",),
    "closing_letter": ("client care letter - closing",),
}


def step_links(ctx: Context, key: str) -> list[dict[str, str]]:
    if not ctx.folder_path or not ctx.surname:
        return []
    out: list[dict[str, str]] = []
    top = listing(ctx, ctx.folder_path) or []
    for item in top:
        name, low, url = str(item.get("name") or ""), str(item.get("name") or "").lower(), str(item.get("webUrl") or "")
        if not url:
            continue
        if "folder" in item and kind_of(name).kind in _STEP_FOLDERS.get(key, ()):
            out.append({"label": f"Open the folder {name}", "url": url})
        if "file" in item and low.startswith(_STEP_FILES.get(key, ())) and _STEP_FILES.get(key):
            out.append({"label": f"Open {name}", "url": url})
    if key in ("court_pack", "court_email"):
        for name in final_form_names(ctx, order_codes(ctx)):
            found = find_file(ctx, form_paths(ctx), name)
            link = path_link(ctx, found) if found else None
            if link:
                out.append(link)
    if key == "statement":
        link = path_link(ctx, f"{prelim_path(ctx)}/WS.{ctx.surname}.docx")
        if link:
            out.append(link)
    return out[:8]


def form_paths(ctx: Context) -> list[str]:
    return [prelim_path(ctx), ctx.folder_path]


_SIGNED_CACHE: dict[tuple[str, str], bool] = {}
_NEEDS_CHECK: dict[tuple[str, str], bool] = {}


def is_signed_pdf_at(ctx: Context, folder: str, item: dict[str, Any]) -> bool:
    from documents import pdf_signature

    key = (f"{folder}/{item.get('name')}", str(item.get("lastModifiedDateTime") or item.get("size") or ""))
    if key not in _SIGNED_CACHE:
        try:
            verdict = pdf_signature.assess(download(key[0]))
        except Exception:
            _NEEDS_CHECK[key] = True
            return True
        _NEEDS_CHECK[key] = verdict.status == pdf_signature.UNVERIFIABLE
        _SIGNED_CACHE[key] = verdict.status != pdf_signature.UNSIGNED
    return _SIGNED_CACHE[key]


def needs_a_person_at(folder: str, item: dict[str, Any]) -> bool:
    key = (f"{folder}/{item.get('name')}", str(item.get("lastModifiedDateTime") or item.get("size") or ""))
    return _NEEDS_CHECK.get(key, False)


def ws_to_check(ctx: Context) -> str:
    from onboarding.pipeline import markers

    wanted = set(finished_name_aliases(signed_ws_name(ctx)))
    for path in markers.clients_docs_paths(ctx):
        for item in listing(ctx, path) or []:
            if "file" in item and str(item.get("name") or "").lower() in wanted and is_signed_pdf_at(ctx, path, item) and needs_a_person_at(path, item):
                return f"{path}/{item['name']}"
    return ""


def signed_ws(ctx: Context) -> str:
    from onboarding.pipeline import markers

    wanted = set(finished_name_aliases(signed_ws_name(ctx)))
    for path in markers.clients_docs_paths(ctx):
        for item in listing(ctx, path) or []:
            if "file" in item and str(item.get("name") or "").lower() in wanted and is_signed_pdf_at(ctx, path, item):
                return f"{path}/{item['name']}"
    return ""


def notice_pdf(ctx: Context) -> str:
    for name in files_in(ctx, prelim_path(ctx)):
        if is_notice(name) and name.lower().endswith(".pdf"):
            return f"{prelim_path(ctx)}/{name}"
    return ""


_DRAFT_RE = re.compile(r"(?i)(?<![a-z])draft(?![a-z])")


def is_draft_name(name: str) -> bool:
    return bool(_DRAFT_RE.search(name))



_WORD_PARTS_RE = re.compile(r"^word/(?:document|header\d*|footer\d*|footnotes|endnotes)\.xml$")


def paper_text(name: str, data: bytes) -> str:
    low = str(name or "").lower()
    try:
        if low.endswith(".pdf"):
            from onboarding.pipeline import client_letters

            return client_letters.pdf_text(data)
        if low.endswith(".docx"):
            import io
            import zipfile

            parts = []
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for part in archive.namelist():
                    if _WORD_PARTS_RE.match(part):
                        xml = archive.read(part).decode("utf-8", "replace")
                        xml = re.sub(r"</w:p>|<w:tab/>|<w:br/>|<w:cr/>", "\n", xml)
                        parts.append(html.unescape(re.sub(r"<[^>]+>", "", xml)))
            return "\n".join(parts)
    except Exception:
        return ""
    return ""


def _folded(text: str) -> str:
    import unicodedata

    folded = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in folded if not unicodedata.combining(ch)).lower().replace("'", "").replace("’", "")


def _party_keys(name: str, *extra: str) -> list[str]:
    from recipient_identity import name_tokens

    words = name_tokens(name)
    keys = words[1:] if len(words) > 1 else words
    keys += [w for e in extra for w in name_tokens(e)]
    return [k for k in dict.fromkeys(keys) if len(k) >= 2]


def names_the_party(text: str, name: str, *extra: str) -> bool:
    keys = _party_keys(name, *extra)
    if not keys:
        return False
    folded = _folded(text)
    words = set(re.split(r"[^a-z]+", folded))
    letters = re.sub(r"[^a-z]+", "", folded)
    return any(k in words or (len(k) >= 5 and k in letters) for k in keys)


def wrong_matter(ctx: Context, path: str, data: bytes, *, unreadable: bool = True) -> str:
    name = path.rsplit("/", 1)[-1]
    if not str(ctx.respondent or "").strip():
        return f"{name} could not be checked: the respondent is not recorded on the matter"
    text = paper_text(name, data)
    if not text.strip():
        return f"{name} could not be read to check that it names {ctx.client_name} and {ctx.respondent}; check it by hand" if unreadable else ""
    missing = [who for who, ok in ((ctx.client_name, names_the_party(text, ctx.client_name, ctx.surname)), (ctx.respondent, names_the_party(text, ctx.respondent))) if not ok]
    if missing:
        return (
            f"{name} does not name " + " or ".join(missing) + ", so it may be another client's paper. It was not used: "
            "open it, put the right paper in its place, and run this again"
        )
    return ""


def wrong_prelim_papers(ctx: Context, paths: Iterable[str], datas: Iterable[bytes]) -> list[str]:
    prelim = prelim_path(ctx).lower() + "/"
    return [why for path, data in zip(paths, datas) if path.lower().startswith(prelim) for why in [wrong_matter(ctx, path, data)] if why]


def c8_pdfs(ctx: Context) -> list[str]:
    found = [
        f"{p}/{n}" for p in form_paths(ctx) for n in files_in(ctx, p)
        if _C8_RE.search(n) and n.lower().endswith(".pdf") and not is_draft_name(n)
    ]
    ours = [path for path in found if path.rsplit("/", 1)[-1].lower() == f"c8.{str(ctx.surname or '').lower()}.pdf"]
    return ours[:1] if ours else found


def _folder_groups(code: str) -> set[str]:
    from agwu.folder_index import FOLDER_CODE_OF

    return {FOLDER_CODE_OF[part] for part in str(code or "").upper().split("-") if part in FOLDER_CODE_OF}


def court_orders_folder(ctx: Context, prefer: Iterable[str] = ()) -> str:
    mine = _court_orders_folders(ctx)

    def one(names: list[str]) -> str:
        return f"{ctx.folder_path}/{names[0]}" if len(names) == 1 else ""

    for code in [*prefer, *order_codes(ctx)]:
        if code in mine:
            return one(mine[code])
        wanted = _folder_groups(code) or {code}
        names = [n for key, ns in mine.items() if key and (wanted & (_folder_groups(key) or {key})) for n in ns]
        if names:
            return one(names)
    if "" in mine:
        return one(mine[""])
    return one([name for names in mine.values() for name in names])


def _court_orders_folders(ctx: Context) -> dict[str, list[str]]:
    mine: dict[str, list[str]] = {}
    for name in folder_names(ctx):
        found = kind_of(name, ctx.surname)
        if found.kind == "court_orders" and found.suffix:
            mine.setdefault(found.code, []).append(name)
    return mine


def court_orders_folders(ctx: Context) -> list[str]:
    return [f"{ctx.folder_path}/{name}" for names in _court_orders_folders(ctx).values() for name in names]


def process_server_folders(ctx: Context) -> list[str]:
    return [f"{ctx.folder_path}/{name}" for name in folder_names(ctx) if kind_of(name, ctx.surname).kind == "correspondence_process_server"]


def file_text(ctx: Context, path: str) -> str:
    if not path.lower().endswith(".pdf"):
        return ""
    try:
        from onboarding.pipeline import client_letters

        return client_letters.pdf_text(download(path))
    except Exception:
        return ""


_REFUSAL_WORDS_RE = re.compile(r"not currently think there is enough evidence|\brefus(?:ed|al|e|es)\b", re.I)
_GRANTED_WORDS_RE = re.compile(r"\bit is ordered\b|\border (?:is |has been )?(?:made|granted)\b", re.I)


def is_refusal_text(text: str) -> bool:
    from onboarding.pipeline import orders_made

    flat = re.sub(r"\s+", " ", str(text or ""))
    if orders_made.minded_to_refuse(flat):
        return True
    return bool(_REFUSAL_WORDS_RE.search(flat)) and not _GRANTED_WORDS_RE.search(flat)


def is_refusal_order(ctx: Context, path: str) -> bool:
    return is_refusal_text(file_text(ctx, path))


def _soft_copy_texts(ctx: Context) -> list[str]:
    forms = [
        f"{p}/{n}" for p in form_paths(ctx) for n in files_in(ctx, p)
        if n.lower().endswith(".pdf") and re.search(r"\bfl401\b|\bc100\b|\bc1a\b", n, re.I)
    ]
    return [file_text(ctx, p) for p in (signed_ws(ctx), notice_pdf(ctx), *forms) if p]


def court_files(ctx: Context) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    from onboarding.pipeline import court_copies

    court: list[tuple[str, str]] = []
    ours: list[tuple[str, str]] = []
    soft: list[str] | None = None
    for folder in court_orders_folders(ctx):
        for file in files_in(ctx, folder):
            path = f"{folder}/{file}"
            text = "" if court_copies.issue_marker("", file) else file_text(ctx, path)
            if soft is None and not court_copies.issue_marker(text, file):
                soft = _soft_copy_texts(ctx)
            is_court, why = court_copies.verdict(file, text, soft or [])
            (court if is_court else ours).append((path, why))
    return court, ours


def court_has_it(ctx: Context) -> str:
    court, _ours = court_files(ctx)
    if court:
        path, why = court[0]
        folder, _, name = path.rpartition("/")
        return f"the client's {folder.rsplit('/', 1)[-1]} folder holds the court's file {name} ({why}), so the application is with the court."
    return ""


def copies_note(ctx: Context) -> list[str]:
    return [
        f"{path.rsplit('/', 1)[-1]} in Court-Orders is not counted as the court's: {why}."
        for path, why in court_files(ctx)[1]
    ]


def court_documents(ctx: Context) -> list[str]:
    out = []
    for path, _why in court_files(ctx)[0]:
        name = path.rsplit("/", 1)[-1]
        low = name.lower()
        if " email-" in low or low.startswith("sos ") or is_c8(name):
            continue
        out.append(path)
    return out


_SOS_FORM_RE = re.compile(r"fl[\s._-]?415|statement[\s._-]*of[\s._-]*service", re.I)


def is_statement_of_service_form(name: str) -> bool:
    return bool(_SOS_FORM_RE.search(name))


_COURT_FINAL_FORM_RE = re.compile(r"^(fl401|c100|c1a)[\W_]*final[\W_]*document\.pdf$", re.I)


_COURT_REPLY_COPY_RE = re.compile(r"^court reply \d+-\d+ (?P<rest>.+\.pdf)$", re.I)
_FORM_CODE_RE = re.compile(r"(?<![a-z0-9])(fl401|c100|c1a)(?![a-z0-9])", re.I)


def court_final_form(court_paths: Iterable[str], final_name: str) -> str:
    code = final_name.split(".", 1)[0].lower()
    for path in court_paths:
        name = path.rsplit("/", 1)[-1]
        match = _COURT_FINAL_FORM_RE.match(name)
        if match and match.group(1).lower() == code:
            return path
        copy = _COURT_REPLY_COPY_RE.match(name)
        if copy and not re.search(r"fl404|fl402|fl415|notice|cover|order", copy.group("rest"), re.I):
            codes = {m.group(1).lower() for m in _FORM_CODE_RE.finditer(copy.group("rest"))}
            if codes == {code}:
                return path
    return ""


_STOCK_LEAFLET_RE = re.compile(r"^(?:fjypb|our childs plan|president of the family division|family court privacy notice)\b", re.I)


def served_documents(ctx: Context) -> tuple[list[str], list[str]]:
    codes = order_codes(ctx)
    court = court_documents(ctx)
    paths = [
        p for p in court
        if not is_notice(p.rsplit("/", 1)[-1]) and not is_statement_of_service_form(p.rsplit("/", 1)[-1]) and not _STOCK_LEAFLET_RE.match(p.rsplit("/", 1)[-1])
    ]
    missing = [] if paths else [f"the court's order in a Court-Orders folder ({step_ref('court_reply')})"]
    for name, found in [(n, court_final_form(court, n)) for n in final_form_names(ctx, codes)] + [
        (signed_ws_name(ctx), signed_ws(ctx))
    ]:
        if found:
            if found not in paths:
                paths.append(found)
        else:
            missing.append(name)
    sealed_notice = [p for p in court if is_notice(p.rsplit("/", 1)[-1])]
    notice = sealed_notice[:1] or ([notice_pdf(ctx)] if notice_pdf(ctx) else [])
    paths += notice
    if not notice:
        missing.append("the Notice of Acting PDF")
    return [p for p in paths if not is_c8(p.rsplit("/", 1)[-1])], missing


def _squashed(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def c8_details_in(ctx: Context, name: str, data: bytes) -> list[str]:
    if not ctx.has_c8:
        return []
    text = _squashed(paper_text(name, data))
    found = []
    for label, value in (("postcode", ctx.postcode), ("email address", ctx.email)):
        squashed = _squashed(value)
        if len(squashed) >= 5 and squashed in text:
            found.append(label)
    return found


def keep_c8_details_back(ctx: Context, files: list[tuple[str, bytes]]) -> tuple[list[tuple[str, bytes]], str]:
    kept, held = [], []
    for name, data in files:
        found = c8_details_in(ctx, name, data)
        if found:
            held.append(f"{name} (it shows the client's {' and '.join(found)})")
        else:
            kept.append((name, data))
    if not held:
        return files, ""
    return kept, "Left out for C8: " + "; ".join(held) + ". Serve a copy with those details removed."


_ENCLOSURE_RULES = (
    (re.compile(r"^fl404([ab]?)\b|fl404", re.I), "order"),
    (re.compile(r"cover[\s._-]*letter", re.I), "Cover Letter to Respondent"),
    (re.compile(r"^(fl401|c100|c1a)(?:final|[\s._-])", re.I), "application"),
    (re.compile(r"notice[\s._-]*of[\s._-]*proceedings|fl402", re.I), "FL402 Notice of Proceedings"),
    (re.compile(r"privacy[\s._-]*notice", re.I), "Privacy Notice"),
    (re.compile(r"^ws[\s._-]", re.I), "Applicant's Witness Statement"),
    (re.compile(r"notice[\s._-]*of[\s._-]*acting", re.I), "Our Notice of Acting"),
)


def enclosure_label(name: str, codes: Iterable[str] = ()) -> str:
    for pattern, label in _ENCLOSURE_RULES:
        match = pattern.search(name)
        if not match:
            continue
        if label == "order":
            return f"FL404 {order_phrase(codes)}"
        if label == "application":
            return f"{match.group(1).upper()} Application"
        return label
    stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", name)
    return " ".join(stem.replace("_", " ").split())


_NOTICE_OF_HEARING_RE = re.compile(r"notice[\s._-]*of[\s._-]*(?:proceedings|hearing)|fl402", re.I)
_POSTCODE_RE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b")
_HEARING_BLOCK_RE = re.compile(r"(?=Hearing\s+\d+\s*:)")


def parse_hearing_location(text: str, date_iso: str = "") -> tuple[str, str]:

    found: list[tuple[str, str]] = []
    for block in _HEARING_BLOCK_RE.split(text or ""):
        loc = re.search(r"Location:[ \t]*([^\n]+)(?:\n([^\n:]+))?", block)
        if not loc:
            continue
        line = " ".join(loc.group(1).split())
        if not _POSTCODE_RE.search(line) and loc.group(2):
            joined = f"{line} {' '.join(loc.group(2).split())}"
            if _POSTCODE_RE.search(joined):
                line = joined
        day = re.search(r"Date:[ \t]*(\d{1,2}\s+[A-Za-z]+\s+\d{4})", block)
        iso = ""
        if day:
            try:
                iso = dt.datetime.strptime(" ".join(day.group(1).split()), "%d %B %Y").date().isoformat()
            except ValueError:
                iso = ""
        name, _, address = line.partition(",")
        found.append((iso, f"{name.strip()}\t{address.strip()}"))
    if date_iso:
        found = [row for row in found if row[0] == date_iso]
    if len(found) != 1:
        return "", ""
    name, _, address = found[0][1].partition("\t")
    return name, address


def hearing_location(ctx: Context, date_iso: str = "") -> tuple[str, str]:

    def read() -> tuple[str, str]:
        try:
            import io

            from pypdf import PdfReader

            given = given_facts.current()
            for path in given.papers if given else court_documents(ctx):
                name = path.rsplit("/", 1)[-1]
                if _NOTICE_OF_HEARING_RE.search(name) and name.lower().endswith(".pdf"):
                    reader = PdfReader(io.BytesIO(download(path)))
                    text = "\n".join((page.extract_text() or "") for page in reader.pages[:3])
                    got = parse_hearing_location(text, date_iso)
                    if got[0]:
                        return got
        except Exception:
            return "", ""
        return "", ""

    return ctx.cached(f"hearing-location:{date_iso}", read)


_VIDEO_HEARING_RE = re.compile(
    r"listed for a hearing (?:via|by) (?:CVP|video)|hearing will take place (?:remotely )?(?:by|via) (?:video|CVP)|\blocation:\s*video\b"
    r"|sitting remotely (?:via|by) CVP|\bat \d{1,2}[:.]\d{2}\s*(?:am|pm)? via CVP\b", re.I)
_IN_PERSON_HEARING_RE = re.compile(r"\bto be attended in person\b|\ballowing [\w ]{1,20} in person at\b|\bwill be an attended hearing at\b", re.I)


def _names_the_day(flat: str, day: dt.date) -> bool:
    return bool(re.search(rf"(?<!\d){day.day}(?:st|nd|rd|th)?\s+(?:of\s+)?{day:%B}\s+{day.year}\b", flat, re.I))


def mode_in(text: str, day: dt.date) -> str:
    flat = " ".join(str(text or "").split())
    if not _names_the_day(flat, day):
        return ""
    video, person = bool(_VIDEO_HEARING_RE.search(flat)), bool(_IN_PERSON_HEARING_RE.search(flat))
    return "video" if video and not person else "in person" if person and not video else ""


_ESTIMATE_RE = re.compile(
    r"(?:time estimate(?: for (?:the )?hearing)?(?: of| is|:)?|estimated length:?|\ballowing)\s+(?:0 days?,?\s*)?"
    r"(?:(?P<h>\d{1,2}|one|two|three)[\s-]*hours?)?(?:\s*and)?\s*(?:(?P<m>\d{1,3})[\s-]*min(?:ute)?s?)?", re.I)


def minutes_in(text: str, day: dt.date) -> int:
    flat = " ".join(str(text or "").split())
    if not _names_the_day(flat, day):
        return 0
    words = {"one": 1, "two": 2, "three": 3}
    found = set()
    for m in _ESTIMATE_RE.finditer(flat):
        hours = words.get((m.group("h") or "").lower()) or int(m.group("h") or 0)
        found.add(hours * 60 + int(m.group("m") or 0))
    found.discard(0)
    return found.pop() if len(found) == 1 else 0


def hearing_minutes(ctx: Context, hearing: dict[str, Any]) -> int:
    if hearing.get("duration_stated", True):
        return int(hearing.get("duration_minutes") or 0)
    try:
        day = dt.date.fromisoformat(str(hearing.get("hearing_date") or "")[:10])
        given = given_facts.current()
        said = {minutes_in(file_text(ctx, path), day) for path in (given.papers if given else court_documents(ctx))} - {0}
    except Exception:
        return 0
    return said.pop() if len(said) == 1 else 0


def hearing_mode(ctx: Context, hearing: dict[str, Any]) -> str:
    known = str(hearing.get("mode") or "").strip()
    if known:
        return known
    try:
        day = dt.date.fromisoformat(str(hearing.get("hearing_date") or "")[:10])
    except ValueError:
        return ""

    def read() -> str:
        try:
            given = given_facts.current()
            said = {mode_in(file_text(ctx, path), day) for path in (given.papers if given else court_documents(ctx))} - {""}
            return said.pop() if len(said) == 1 else ""
        except Exception:
            return ""

    return ctx.cached(f"hearing-mode:{day.isoformat()}", read)


def enclosed_list(body: str, names: Iterable[str]) -> str:
    items = "".join(f"<div>- {html.escape(n)}</div>\n" for n in names)
    return re.sub(r"(<div><b>Enclosed:</b></div>\n)(?:<div>- [^\n]*</div>\n)+", lambda m: m.group(1) + items, body, count=1)


def order_phrase(codes: Iterable[str]) -> str:
    names = [ORDER_NAMES[c] for c in codes if c in ORDER_NAMES]
    return " and ".join(names) or "Court Order"


def respondent_details(ctx: Context) -> dict[str, str]:
    from documents import draft_orders as fl

    party = fl.party_by_role(fl.load_parties(ctx.matter_id), {"respondent", "respondant", "other party"})
    return {
        "name": fl.clean_text(party.get("display_name") or ctx.respondent),
        "dob": fl._dmy(party.get("dob_iso")),
        "address": fl.order_address(party.get("address_text")),
        "phone": fl.clean_text(party.get("phone_primary") or party.get("phone_digits")),
    }


def respondent_served_name(ctx: Context) -> str:
    try:
        from documents import draft_orders as fl

        party = fl.party_by_role(fl.load_parties(ctx.matter_id), {"respondent", "respondant", "other party"})
        name = fl.clean_text(party.get("display_name") or ctx.respondent)
        title = fl.person_title(party.get("title"), party.get("sex") or party.get("gender"))
    except Exception:
        return "the Respondent"
    if not name or not title:
        return "the Respondent"
    return f"{title} {name.title() if name.isupper() else name}"


def hearing_folder_date(ctx: Context):
    dates = [found.date for found in (kind_of(name) for name in folder_names(ctx)) if found.kind == "hearing" and found.date]
    return max(dates) if dates else None


def long_day(day) -> str:
    return f"{day.day} {day:%B %Y}"


def hearing_date(ctx: Context) -> str:
    newest = hearing_folder_date(ctx)
    return long_day(newest) if newest else ""




def surname_as_written(name: str) -> str:
    parts = [p for p in re.split(r"\s+", re.sub(r"(?:\s*\([^)]*\))+\s*$", "", str(name or "")).strip()) if p]
    if not parts:
        return ""
    last = parts[-1]
    return last.title() if last.isupper() or last.islower() else last


_NAME_TITLES = frozenset({"mr", "mrs", "ms", "miss", "mx", "dr", "master"})


def _word_as_written(word: str) -> str:
    return word.title() if word.isupper() or word.islower() else word


def first_last_name(name: str) -> str:
    text = " ".join(str(name or "").split())
    if text.startswith("["):
        return text
    parts = re.sub(r"(?:\s*\([^)]*\))+\s*$", "", text).split()
    while len(parts) > 2 and parts[0].rstrip(".").lower() in _NAME_TITLES:
        parts = parts[1:]
    if not parts:
        return ""
    if len(parts) == 1:
        return _word_as_written(parts[0])
    return f"{_word_as_written(parts[0])} {_word_as_written(parts[-1])}"


def full_name_title(applicant: str, respondent: str) -> str:
    front, back = first_last_name(applicant), first_last_name(respondent)
    return f"{front} v {back}" if front and back else ""


_PARTIES_SPLIT_RE = re.compile(r"\s+(?:v|-v-)\s+", re.I)


def full_name_title_of(title: str) -> str:
    typed = " ".join(str(title or "").split())
    sides = _PARTIES_SPLIT_RE.split(typed)
    if len(sides) != 2:
        return typed
    return full_name_title(sides[0], sides[1]) or typed


def case_name(ctx: Context) -> str:
    return full_name_title(ctx.client_name, ctx.respondent)


def case_name_surnames(ctx: Context) -> str:
    applicant, respondent = surname_as_written(ctx.client_name), surname_as_written(ctx.respondent)
    return f"{applicant} v {respondent}" if applicant and respondent else ""


def case_name_forms(ctx: Context) -> list[str]:
    forms = [case_name(ctx), case_name_surnames(ctx)]
    return [f for i, f in enumerate(forms) if f and f not in forms[:i]]


def court_case_number(ctx: Context) -> str:
    from onboarding.pipeline import step_statement

    given = given_facts.current()
    if given and given.case_ref:
        return given.case_ref
    found = step_statement.court_case_number(ctx)
    if found:
        return found
    try:
        from onboarding.pipeline import hearings as hh

        for hearing in hh.upcoming(ctx):
            ref = str(hearing.get("case_ref") or "").strip()
            if ref:
                return ref
        for hearing in reversed(hh.past(ctx)):
            ref = str(hearing.get("case_ref") or "").strip()
            if ref:
                return ref
    except Exception:
        pass
    return ""


FAMILY_REF, CHILDREN_REF = "court_family", "court_children"
FAMILY_ORDER_CODES = frozenset({"NMO", "OO"})
CHILDREN_ORDER_CODES = frozenset({"PSO", "CAO", "SIO"})


def matter_case_numbers(ctx: Context) -> dict[str, str]:
    found: dict[str, str] = {}
    try:
        import clientdb_sql

        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            for kind in (FAMILY_REF, CHILDREN_REF):
                cur.execute(
                    "SELECT ref_value FROM matter_references WHERE matter_id = ? AND ref_type = ? ORDER BY is_primary DESC, updated_utc DESC",
                    (ctx.matter_id, kind),
                )
                row = cur.fetchone()
                if row and str(row[0] or "").strip():
                    found[kind] = str(row[0]).strip()
    except Exception:
        return {}
    return found


def hearing_covers_both(hearing: dict[str, Any] | None) -> bool:
    codes = {c for c in re.split(r"[^A-Za-z]+", str((hearing or {}).get("order_types") or "").upper()) if c}
    return bool(codes & FAMILY_ORDER_CODES) and bool(codes & CHILDREN_ORDER_CODES)


def case_numbers(ctx: Context, hearing: dict[str, Any] | None, single: str) -> list[str]:
    if hearing_covers_both(hearing):
        held = matter_case_numbers(ctx)
        if held.get(FAMILY_REF) and held.get(CHILDREN_REF) and held[FAMILY_REF] != held[CHILDREN_REF]:
            return with_consolidated(ctx, [held[FAMILY_REF], held[CHILDREN_REF]])
    return with_consolidated(ctx, [single]) if single else []


_CONSOLIDATED_RE = re.compile(r"\b(?:is|are|be|stand|stands)\s+(?:hereby\s+)?consolidated\b", re.I)
_SENTENCE_END_RE = re.compile(r"(?<!\bno)(?<!\bNo)(?<![\s(][a-z])\.\s+(?=[A-Z0-9])")
_NOT_YET_RE = re.compile(r"\b(?:whether|if|should|may|might|could|not|unless|until|seeks?|requests?|proposes?)\b", re.I)
_LEAD_AFTER_RE = re.compile(r"^\W*(?:(?:shall|will|is|to|being|be|as|the)\s+){1,4}lead\b", re.I)
_LEAD_BEFORE_RE = re.compile(r"\blead\s+(?:case|file|matter|number)\s*(?:(?:shall|will|is|to|being|be|number)\s*){0,3}:?\s*$", re.I)


def consolidation(text: str) -> tuple[list[str], str]:
    from email_sorter_common import FAMILY_CASE_NUMBER_RE

    flat = re.sub(r"\b([A-Z]{2}\d{2})\s+([A-Z]\d{5})\b", r"\1\2", " ".join(str(text or "").split()))
    numbers: list[str] = []
    lead = ""
    for found in _CONSOLIDATED_RE.finditer(flat):
        before = _SENTENCE_END_RE.split(flat[max(0, found.start() - 200) : found.start()])[-1]
        after = _SENTENCE_END_RE.split(flat[found.start() : found.end() + 600])
        if _NOT_YET_RE.search(before):
            continue
        sentence = before + after[0] + (". " + after[1] if len(after) > 1 and re.search(r"\blead\b", after[1], re.I) else "")
        for hit in FAMILY_CASE_NUMBER_RE.finditer(sentence):
            number = hit.group(0).upper()
            if number not in numbers:
                numbers.append(number)
            if _LEAD_AFTER_RE.search(sentence[hit.end() :]) or _LEAD_BEFORE_RE.search(sentence[: hit.start()]):
                lead = number
    return numbers, lead


def _consolidations(ctx: Context) -> list[tuple[list[str], str, str]]:
    out = []
    for path in court_documents(ctx):
        text = file_text(ctx, path)
        numbers, lead = consolidation(text)
        if numbers:
            out.append((numbers, lead, text.upper()))
    return out


def with_consolidated(ctx: Context, numbers: list[str]) -> list[str]:
    try:
        orders = ctx.cached("court-consolidations", lambda: _consolidations(ctx))
    except Exception:
        return numbers
    held = [n.upper() for n in numbers]
    leads: set[str] = set()
    for joined, lead, text in orders:
        if any(n in text for n in held):
            held += [n for n in joined if n not in held]
            leads |= {lead} - {""}
    if len(held) == len(numbers):
        return numbers
    return sorted(held, key=lambda n: (0 if re.match(r"[A-Z]{2}\d{2}F", n) else 1, 0 if n in leads else 1))


def case_heading(numbers: list[str], *, subject: bool = False) -> str:
    return (" & " if subject else " and ").join(numbers)


def duration_phrase(minutes: int) -> str:
    if minutes >= 60 and minutes % 60 == 0:
        hours = minutes // 60
        return "1 hour" if hours == 1 else f"{hours} hours"
    return f"{minutes} minutes"




def load_template(filename: str) -> tuple[str, str]:
    message = BytesParser(policy=policy.default).parsebytes((TEMPLATES_DIR / filename).read_bytes())
    subject = " ".join(str(message.get("Subject") or "").split())
    body = ""
    for part in message.walk():
        if part.get_content_type() == "text/html":
            body = str(part.get_content())
    if not subject or "<html" not in body:
        raise RuntimeError(f"The email template {filename} is missing a subject or an HTML body.")
    return subject, body[body.index("<html") :]


def fill(text: str, values: dict[str, str], *, escape: bool) -> str:
    for marker, value in values.items():
        text = text.replace("{{" + marker + "}}", html.escape(value) if escape else value)
    if "{{" in text or "}}" in text:
        raise RuntimeError("An unfilled placeholder was left in the email.")
    return text


def drop_lines(body: str, markers: Iterable[str]) -> str:
    for marker in markers:
        body = re.sub(r"[ \t]*<div>[^\n]*\{\{" + re.escape(marker) + r"\}\}[^\n]*</div>\n?", "", body)
    return body


def attachment(name: str, data: bytes) -> dict[str, str]:
    return {"@odata.type": "#microsoft.graph.fileAttachment", "name": name, "contentBytes": base64.b64encode(data).decode("ascii")}


MAIL_CLIENT_TTL_SECONDS = 600.0
_MAIL_CLIENT: dict[str, Any] = {}


def mail_client():
    import time

    from agents.onboarding_loa import graph_mail_client_from_env

    fresh = _MAIL_CLIENT and _MAIL_CLIENT["source"] is graph_mail_client_from_env and time.monotonic() - _MAIL_CLIENT["at"] < MAIL_CLIENT_TTL_SECONDS
    if fresh:
        return _MAIL_CLIENT["client"]
    try:
        client = graph_mail_client_from_env()
    except SystemExit as exc:
        raise RuntimeError(f"the mailbox is not set up on this machine ({exc})") from None
    _MAIL_CLIENT.update(at=time.monotonic(), client=client, source=graph_mail_client_from_env)
    return client


def make_draft(
    ctx: Context,
    *,
    subject: str,
    html_body: str,
    to: list[str],
    files: list[tuple[str, bytes]],
    source: str,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    auto_send: bool = False,
    watch_step: str = "",
    watch_round: int = 0,
    mail_class: str = "",
) -> dict[str, Any]:
    from documents.placeholder_check import with_unfinished_note
    from graph_mail_safe_ops import _prepare_draft_body, _recipient_rows, add_attachment_to_message, draft_categories, post_draft_payload

    payload = {
        "subject": subject,
        "body": {"contentType": "HTML", "content": _prepare_draft_body(html_body, "HTML")},
        "toRecipients": _recipient_rows(to),
        "ccRecipients": _recipient_rows(list(cc or [])),
        "bccRecipients": _recipient_rows(list(bcc or [])),
        "isDraft": True,
        "categories": draft_categories(),
    }
    noted = with_unfinished_note({**payload, "attachments": [attachment(n, d) for n, d in files]})
    unfinished = noted["body"] != payload["body"]
    payload["subject"], payload["body"] = noted["subject"], noted["body"]
    guarded_path()
    client = mail_client()
    created = post_draft_payload(client, payload, matter_id=ctx.matter_id, client_name=ctx.client_name, source=source, auto_send=auto_send)
    draft_id = str((created or {}).get("id") or "")
    if not draft_id:
        raise RuntimeError("Outlook did not return the new draft.")
    try:
        with tempfile.TemporaryDirectory(prefix="caseflow-draft-") as tmp:
            for i, (name, data) in enumerate(files):
                local = Path(tmp) / f"{i}-{Path(name).name}"
                local.write_bytes(data)
                add_attachment_to_message(client, draft_id, local, file_name=name)
    except BaseException:
        with contextlib.suppress(Exception):
            client.graph("DELETE", client.mailbox_path(f"/messages/{draft_id}"))
        raise
    from onboarding.pipeline import note_link

    note_link(ctx, "Open the draft in Outlook", str((created or {}).get("webLink") or ""))
    if auto_send or watch_step:
        _watch_draft(ctx, client, created, draft_id, subject, to, auto_send=auto_send, step=watch_step, round_no=watch_round, mail_class=mail_class, unfinished=unfinished)
    return created


def _watch_draft(ctx: Context, client: Any, created: dict[str, Any], draft_id: str, subject: str, to: list[str], *, auto_send: bool, step: str, round_no: int, mail_class: str, unfinished: bool = False) -> None:
    from onboarding.pipeline import sent_watch

    try:
        message_id = str((created or {}).get("internetMessageId") or "").strip()
        if not message_id:
            fetched = client.graph("GET", client.mailbox_path(f"/messages/{draft_id}"), params={"$select": "internetMessageId"})
            message_id = str((fetched or {}).get("internetMessageId") or "").strip()
        if isinstance(created, dict):
            created["internetMessageId"] = message_id
        sent_watch.record_draft(
            ctx.matter_id, step, round_no, draft_id, message_id, subject, list(to), class_=mail_class,
            web_link=str((created or {}).get("webLink") or ""), auto_send=auto_send,
        )
        if unfinished:
            from onboarding.pipeline import send_gate

            sent_watch.record_arm_refused(draft_id, send_gate.UNFINISHED)
    except Exception:
        pass
    if auto_send and not unfinished:
        from onboarding.pipeline import send_gate

        send_gate.arm_if_enabled(ctx.matter_id, step, draft_id, mail_class, list(to), subject=subject)


BUNDLE_SUBJECT_RE = re.compile(r"\bBundle for (?:the )?Hearing on\s+(.+?)\s*(?:\|\||$)", re.IGNORECASE)
_SUBJECT_DATE_FORMATS = ("%d %B %Y", "%d %b %Y", "%d/%m/%Y", "%d.%m.%Y", "%d/%m/%y", "%d.%m.%y", "%Y-%m-%d", "%d-%m-%Y")


def _subject_day(text: str):

    clean = re.sub(r"^[A-Za-z]+day,?\s+", "", " ".join(str(text or "").split()))
    clean = re.sub(r"\s+at\s+.*$", "", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\b(\d{1,2})(?:st|nd|rd|th)\b", r"\1", clean)
    for fmt in _SUBJECT_DATE_FORMATS:
        try:
            return dt.datetime.strptime(clean, fmt).date()
        except ValueError:
            continue
    return None


def counsel_email(hearing: dict[str, Any]) -> str:
    from onboarding.pipeline import hearings as hh
    from onboarding.pipeline.step_book_counsel import chambers_email

    if not hh.counsel_booked(hearing):
        return ""
    return chambers_email(hearing)[0].strip()


def bundle_counsel_bcc(matter_id: str, subject: str, to: list[str], cc: list[str], bcc: list[str]) -> tuple[list[str], list[str], list[str], str]:
    to, cc, bcc = list(to or []), list(cc or []), list(bcc or [])
    unchanged = (to, cc, bcc, "")
    found = BUNDLE_SUBJECT_RE.search(str(subject or ""))
    day = _subject_day(found.group(1)) if found else None
    if not day or not str(matter_id or "").strip().isdigit():
        return unchanged
    from hearing_calendar import hearing_store
    from onboarding.pipeline import hearings as hh

    try:
        rows = hearing_store.list_hearings("2000-01-01", "2100-12-31", matter_id=int(matter_id))
        on_day = [h for h in hh.ordered(rows) if hh.date_of(h) and hh.date_of(h) <= day <= (hh.last_date_of(h) or hh.date_of(h))]
        emails = {e.lower(): e for e in (counsel_email(h) for h in on_day) if e}
    except Exception:
        return unchanged
    if len(emails) != 1:
        return unchanged
    counsel = next(iter(emails.values()))
    key = counsel.lower()
    if not [a for a in to if str(a).strip().lower() != key]:
        return unchanged
    to = [a for a in to if str(a).strip().lower() != key]
    cc = [a for a in cc if str(a).strip().lower() != key]
    if key not in {str(a).strip().lower() for a in bcc}:
        bcc.append(counsel)
    return to, cc, bcc, counsel


def placeholder_refusal(exc: Exception) -> str:
    return f"Nothing was drafted: {str(exc).split(': ', 1)[-1]}. Fill it in the document or on the matter, then run this again."


def alert(text: str, matter_id: str = "") -> dict[str, Any]:
    try:
        from monitoring import telegram_secretary_alert

        return dict(telegram_secretary_alert.send_secretary_alert(text) or {}) or {"sent": False}
    except Exception as exc:
        return {"sent": False, "reason": type(exc).__name__}




def download(path: str) -> bytes:
    from onboarding.pipeline import step_statement

    given = given_facts.current()
    if given and path in given.papers:
        return Path(path.removeprefix(given_facts.LOCAL)).read_bytes()
    folder, _, name = path.rpartition("/")
    return step_statement._download({"_dir": folder, "name": name})


def pdf_of(path: str, token: str) -> bytes:
    import graph_files

    with tempfile.TemporaryDirectory(prefix="caseflow-pdf-") as tmp:
        out = Path(tmp) / "out.pdf"
        graph_files.convert_to_pdf(path, out, token)
        return out.read_bytes()


def guarded_path(destination: str = "") -> str:
    from onboarding.pipeline import folder_guard

    return folder_guard.before_write(destination)


def upload_new(data: bytes, destination: str, token: str) -> str:
    with tempfile.TemporaryDirectory(prefix="caseflow-up-") as tmp:
        local = Path(tmp) / Path(destination).name
        local.write_bytes(data)
        return upload_new_file(local, destination, token)


def upload_new_file(local: Path, destination: str, token: str) -> str:
    import graph_files

    destination = guarded_path(destination)
    try:
        graph_files.upload(local, destination, token, conflict_behavior="fail")
    except urllib.error.HTTPError as exc:
        if exc.code == 409:
            return "exists"
        raise
    return "created"


def safe_name(value: str) -> str:
    clean = re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", str(value or ""))).strip(" .")
    if len(clean) <= 80:
        return clean or "attachment"
    stem, dot, ext = clean.rpartition(".")
    if dot and stem and 0 < len(ext) <= 10 and " " not in ext:
        return f"{stem[: 79 - len(ext)].rstrip(' .')}.{ext}"
    return clean[:80].rstrip(" .")




def triggers(ctx: Context, kind: str, *, include_consumed: bool = False, db_path: Any = None) -> list[dict[str, Any]]:
    import ops_db

    with ops_db.connect(db_path) as conn:
        return ops_db.pipeline_triggers(conn, ctx.matter_id, kind=kind, include_consumed=include_consumed)


def consume(trigger_id: int, *, db_path: Any = None) -> None:
    import ops_db

    with ops_db.connect(db_path) as conn:
        ops_db.consume_pipeline_trigger(conn, int(trigger_id))
        conn.commit()


def handled(ctx: Context, step: str, *, db_path: Any = None) -> set[str]:
    from onboarding.pipeline import OUTSIDE_EVENT, events

    return {
        str(e.get("instance") or "")
        for e in events(ctx.matter_id, limit=2000, db_path=db_path)
        if e["step"] == step and e["status"] in ("ok", OUTSIDE_EVENT) and e.get("instance")
    }


def handled_events(ctx: Context, step: str, *, db_path: Any = None) -> list[dict[str, Any]]:
    from onboarding.pipeline import OUTSIDE_EVENT, events

    seen: dict[str, dict[str, Any]] = {}
    for e in events(ctx.matter_id, limit=2000, db_path=db_path):
        key = str(e.get("instance") or "")
        if e["step"] == step and e["status"] in ("ok", OUTSIDE_EVENT) and key and key not in seen:
            seen[key] = e
    return sorted(seen.values(), key=lambda e: str(e.get("created_utc") or ""))



SENT_TTL_SECONDS = 600.0
_SENT_CACHE: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}


def _recipients(row: dict[str, Any]) -> list[str]:
    out = []
    for field in ("toRecipients", "ccRecipients", "bccRecipients"):
        out += [str(((r or {}).get("emailAddress") or {}).get("address") or "").strip().lower() for r in row.get(field) or []]
    return out


def sent_items(ctx: Context, query: str) -> list[dict[str, Any]]:
    import time

    from graph_mail_safe_ops import search_messages

    key = (ctx.matter_id, " ".join(query.lower().split()))
    hit = _SENT_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < SENT_TTL_SECONDS:
        return hit[1]
    rows = list(search_messages(mail_client(), query, folder="sentitems", top=50) or [])
    _SENT_CACHE[key] = (time.monotonic(), rows)
    return rows


def sent_matching(ctx: Context, query: "str | Iterable[str]", *, subject_has: "str | Iterable[str]", to: str) -> list[dict[str, Any]] | None:
    queries = [query] if isinstance(query, str) else list(query)
    wanted = [subject_has] if isinstance(subject_has, str) else list(subject_has)
    rows: list[dict[str, Any]] = []
    seen: set[Any] = set()
    try:
        for q in queries:
            for row in ctx.cached(f"sent:{q.lower()}", lambda q=q: sent_items(ctx, q)):
                marker = row.get("id") or id(row)
                if marker not in seen:
                    seen.add(marker)
                    rows.append(row)
    except Exception:
        return None

    def norm(text: str) -> str:
        return " ".join(text.lower().replace("||", "|").split())

    wants, address = [norm(w) for w in wanted], str(to or "").strip().lower()
    found = [
        r for r in rows
        if any(want in norm(str(r.get("subject") or "")) for want in wants) and (not address or address in _recipients(r))
    ]
    return sorted(found, key=lambda r: str(r.get("sentDateTime") or ""))


def ordinal(rows: list[dict[str, Any]], trigger_id: int) -> int:
    ids = sorted(int(r["trigger_id"]) for r in rows)
    return ids.index(int(trigger_id)) + 1 if int(trigger_id) in ids else len(ids) + 1


def trigger_message(client, trigger: dict[str, Any]) -> dict[str, Any]:
    from agents.sos_to_court_draft import fetch_message

    try:
        return fetch_message(client, str(trigger["message_id"]))
    except Exception:
        imid = str(trigger.get("internet_message_id") or "").strip()
        if not imid:
            raise
        rows = client.graph(
            "GET",
            client.mailbox_path("/messages"),
            params={"$filter": f"internetMessageId eq '{imid.replace(chr(39), chr(39) * 2)}'", "$select": "id"},
        )
        found = [str(r.get("id") or "") for r in (rows or {}).get("value", []) if r.get("id")]
        if not found:
            raise
        return fetch_message(client, found[0])


def message_attachments(client, message_id: str) -> list[dict[str, Any]]:
    from agents.sos_to_court_draft import fetch_file_attachments

    return fetch_file_attachments(client, message_id)


def email_pdf(client, message_id: str) -> bytes:
    import graph_files

    from documents import print_email_to_pdf as pe

    message = pe.fetch_message_metadata(client, message_id)
    inline = pe.fetch_inline_attachments(client, message_id)
    page = pe.build_email_html(message, inline, include_header=True)
    return pe.graph_convert_bytes_to_pdf(client.mailbox_upn, graph_files.token(), ".html", page)


def court_orders_has(ctx: Context, data: bytes) -> str:
    import hashlib

    want = hashlib.sha256(data).hexdigest()
    for folder in court_orders_folders(ctx):
        for item in listing(ctx, folder) or []:
            if "file" not in item or int(item.get("size") or -1) != len(data):
                continue
            path = f"{folder}/{item.get('name')}"
            try:
                if hashlib.sha256(download(path)).hexdigest() == want:
                    return path
            except Exception:
                continue
    return ""


def printed_by_intake(message_id: str, *, db_path: Any = None) -> str:
    import ops_db

    if not message_id:
        return ""
    try:
        with ops_db.connect(db_path) as conn:
            rows = conn.execute(
                "SELECT state_json FROM agent_jobs WHERE job_type = 'email-print-archive' AND status = 'done' "
                "AND json_extract(payload_json, '$.message_id') = ?",
                (message_id,),
            ).fetchall()
    except Exception:
        return ""
    for (state,) in rows:
        try:
            processed = json.loads(state or "{}").get("processed") or []
        except ValueError:
            continue
        for row in processed:
            if row.get("status") == "printed" and row.get("pdf_destination"):
                return str(row["pdf_destination"])
    return ""


def file_message(
    ctx: Context,
    client,
    message_id: str,
    folder: str,
    prefix: str,
    token: str,
    *,
    decision: dict[str, Any] | None = None,
    email_folder: str = "",
    skip_identical: bool = False,
    email_filed: str = "",
) -> list[str]:
    saved = []
    if decision is None:
        wanted = list(enumerate(message_attachments(client, message_id), start=1))
    elif decision.get("rejection"):
        wanted = []
    else:
        wanted = [(row["index"], decision["items"][row["index"] - 1]) for row in decision["attachments"] if row["action"] == "save"]
    files = [(n, item, base64.b64decode(str(item.get("contentBytes") or ""))) for n, item in wanted]
    if skip_identical and files:
        fresh = [f for f in files if not court_orders_has(ctx, f[2])]
        if not fresh:
            return []
        files = fresh
    email_name = f"{prefix} email-{ctx.surname}.pdf"
    if not email_filed and upload_new(email_pdf(client, message_id), f"{email_folder or folder}/{email_name}", token) == "created":
        saved.append(email_name)
    for n, item, data in files:
        name = f"{prefix}-{n} {safe_name(str(item.get('name') or 'attachment'))}"
        if upload_new(data, f"{folder}/{name}", token) == "created":
            saved.append(name)
    return saved


def court_correspondence_folder(ctx: Context) -> str:
    names = [name for name in folder_names(ctx) if kind_of(name).kind == "correspondence_court"]
    return f"{ctx.folder_path}/{names[0]}" if len(names) == 1 else ""


def set_aside(trigger_id: int, reason: str, *, db_path: Any = None) -> None:
    import ops_db

    with ops_db.connect(db_path) as conn:
        ops_db.void_pipeline_trigger(conn, int(trigger_id), reason)
        conn.commit()


def note_filing(trigger_id: int, filing: dict[str, Any], *, db_path: Any = None) -> None:
    import ops_db

    with ops_db.connect(db_path) as conn:
        row = conn.execute("SELECT match_reasons FROM pipeline_triggers WHERE trigger_id = ?", (int(trigger_id),)).fetchone()
        if row is None:
            return
        try:
            reasons = json.loads(row[0] or "[]")
        except ValueError:
            reasons = []
        if not isinstance(reasons, dict):
            reasons = {"kind": reasons}
        reasons["filing"] = filing
        conn.execute("UPDATE pipeline_triggers SET match_reasons = ? WHERE trigger_id = ?", (json.dumps(reasons, sort_keys=True), int(trigger_id)))
        conn.commit()


def sent_to_court_hashes(ctx: Context) -> set[str]:
    import hashlib

    from onboarding.pipeline import step_court_email

    hashes: set[str] = set()
    for path in step_court_email._attachments(ctx, order_codes(ctx))[0]:
        try:
            hashes.add(hashlib.sha256(download(path)).hexdigest())
        except Exception:
            continue
    return hashes
