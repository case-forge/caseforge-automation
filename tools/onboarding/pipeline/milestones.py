from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import clientdb_sql
from onboarding.pipeline import documenso_signed

MIGRATION_PATH = TOOLS_DIR / "sql" / "tables" / "0051_matter_milestones.sql"
LINK_MIGRATION_PATH = TOOLS_DIR / "sql" / "tables" / "0059_matter_milestones_link.sql"
MILESTONES: tuple[tuple[str, str], ...] = (
    ("contacted", "Contacted"),
    ("papers_signed", "Papers signed"),
    ("filed", "Filed"),
    ("service_requested", "Service requested"),
    ("served", "Served"),
    ("legal_aid_done", "LAA signed"),
    ("invoice_paid", "Invoice paid"),
    ("laa_interim_cert", "LAA interim cert"),
    ("laa_final_cert", "LAA final cert"),
)
KEYS = tuple(k for k, _ in MILESTONES)
MANUAL = ("legal_aid_done", "invoice_paid")
MANUAL_SOURCE = "manual"
SOURCE_DOCUMENSO_WS = "signed on Documenso"
LONDON = ZoneInfo("Europe/London")
FUTURE_SLACK = dt.timedelta(minutes=5)

_COLUMNS = ("matter_id", "milestone", "at_utc", "source", "set_by", "recorded_utc", "link")
_ensured: set[str] = set()


class MilestoneError(ValueError):
    pass


def _ddl_statements(path: Path = MIGRATION_PATH) -> list[str]:
    text = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("--"))
    return [stmt.strip() for stmt in text.split(";") if stmt.strip()]


def ensure_tables(conn) -> None:
    key = f"sqlite:{clientdb_sql._sqlite_path()}" if clientdb_sql._using_sqlite() else "pg"
    if key in _ensured:
        return
    cursor = conn.cursor()
    for stmt in _ddl_statements():
        cursor.execute(stmt)
    if clientdb_sql._using_sqlite():
        cursor.execute("PRAGMA table_info(matter_milestones)")
        if "link" not in {str(r[1]) for r in cursor.fetchall()}:
            cursor.execute("ALTER TABLE matter_milestones ADD COLUMN link TEXT NOT NULL DEFAULT ''")
    else:
        for stmt in _ddl_statements(LINK_MIGRATION_PATH):
            cursor.execute(stmt)
    _ensured.add(key)


def _stamp(moment: dt.datetime) -> str:
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalise_time(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=LONDON)
    return _stamp(moment)


def _check_key(milestone: str) -> str:
    key = str(milestone or "").strip()
    if key not in KEYS:
        raise MilestoneError("unknown milestone")
    return key


def _clean_matter(matter_id: str) -> str:
    key = str(matter_id or "").strip()
    if not key or len(key) > 40 or not key.replace("-", "").replace("_", "").isalnum():
        raise MilestoneError("matter_id is not a matter number")
    return key


def _row(r) -> dict[str, str]:
    return {k: str(v if v is not None else "") for k, v in zip(_COLUMNS, r)}


def stored_all() -> dict[str, dict[str, dict[str, str]]]:
    with clientdb_sql.get_connection() as conn:
        ensure_tables(conn)
        cur = conn.cursor()
        cur.execute(f"SELECT {', '.join(_COLUMNS)} FROM matter_milestones")
        rows = [_row(r) for r in cur.fetchall()]
    out: dict[str, dict[str, dict[str, str]]] = {}
    for row in rows:
        out.setdefault(row["matter_id"], {})[row["milestone"]] = row
    return out


def stored(matter_id: str) -> dict[str, dict[str, Any]]:
    mid = _clean_matter(matter_id)
    with clientdb_sql.get_connection() as conn:
        ensure_tables(conn)
        cur = conn.cursor()
        cur.execute(f"SELECT {', '.join(_COLUMNS)} FROM matter_milestones WHERE matter_id = ?", (mid,))
        rows = {r["milestone"]: r for r in (_row(x) for x in cur.fetchall())}
    out = {key: view(rows.get(key)) | {"can_set": key in MANUAL} for key in KEYS}
    if out["papers_signed"]["at"] and not out["papers_signed"]["link"]:
        try:
            out["papers_signed"]["link"] = marker_links([mid]).get(mid, "")
        except Exception:
            pass
    return out


def view(row: dict[str, str] | None) -> dict[str, Any]:
    row = row or {}
    return {
        "at": row.get("at_utc", ""),
        "source": row.get("source", ""),
        "set_by": row.get("set_by", ""),
        "manual": row.get("source", "") == MANUAL_SOURCE,
        "link": safe_link(row.get("link", "")),
    }


LINK_HOST_SUFFIXES = (".office.com", ".office365.com", ".sharepoint.com", ".live.com")
LINK_MAX_LENGTH = 2000


def safe_link(url: Any) -> str:
    from urllib.parse import urlsplit

    text = str(url or "").strip()
    if not text or len(text) > LINK_MAX_LENGTH or any(ch.isspace() or ord(ch) < 32 for ch in text):
        return ""
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
    except ValueError:
        return ""
    if parts.scheme != "https" or parts.username or parts.password or not host.endswith(LINK_HOST_SUFFIXES):
        return ""
    return text


def record_derived(matter_id: str, milestone: str, at: Any, source: str, *, now: dt.datetime | None = None, link: str = "") -> bool:
    mid, key = _clean_matter(matter_id), _check_key(milestone)
    when = normalise_time(at)
    if not when:
        return False
    recorded = _stamp(now or dt.datetime.now(dt.timezone.utc))
    with clientdb_sql.get_connection() as conn:
        ensure_tables(conn)
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM matter_milestones WHERE matter_id = ? AND milestone = ?", (mid, key))
        if cur.fetchone():
            return False
        cur.execute(
            "INSERT INTO matter_milestones (matter_id, milestone, at_utc, source, set_by, recorded_utc, link) VALUES (?, ?, ?, ?, '', ?, ?)",
            (mid, key, when, str(source or "")[:120], recorded, safe_link(link)),
        )
    return True


def set_by_hand(matter_id: str, milestone: str, at: Any, *, by: str, now: dt.datetime | None = None) -> dict[str, Any]:
    mid, key = _clean_matter(matter_id), _check_key(milestone)
    who = " ".join(str(by or "").split())[:120]
    if not who:
        raise MilestoneError("no signed-in identity to record the time under")
    if key not in MANUAL:
        raise MilestoneError("this milestone is recorded by the system and cannot be set by hand")
    clock = now or dt.datetime.now(dt.timezone.utc)
    if str(at or "").strip():
        when = normalise_time(at)
        if not when:
            raise MilestoneError("that is not a date and time")
        if dt.datetime.fromisoformat(when.replace("Z", "+00:00")) > clock + FUTURE_SLACK:
            raise MilestoneError("that time is in the future")
    else:
        when = _stamp(clock)
    _write(mid, key, when, who, clock)
    return {"matter_id": mid, "milestone": key, "at": when}


def clear_by_hand(matter_id: str, milestone: str, *, by: str, now: dt.datetime | None = None) -> dict[str, Any]:
    mid, key = _clean_matter(matter_id), _check_key(milestone)
    who = " ".join(str(by or "").split())[:120]
    if not who:
        raise MilestoneError("no signed-in identity to record the change under")
    if key not in MANUAL:
        raise MilestoneError("this milestone is recorded by the system and cannot be cleared by hand")
    _write(mid, key, "", who, now or dt.datetime.now(dt.timezone.utc))
    return {"matter_id": mid, "milestone": key, "at": ""}


def _write(matter_id: str, milestone: str, at: str, who: str, clock: dt.datetime) -> None:
    with clientdb_sql.get_connection() as conn:
        ensure_tables(conn)
        cur = conn.cursor()
        cur.execute("DELETE FROM matter_milestones WHERE matter_id = ? AND milestone = ?", (matter_id, milestone))
        cur.execute(
            "INSERT INTO matter_milestones (matter_id, milestone, at_utc, source, set_by, recorded_utc) VALUES (?, ?, ?, ?, ?, ?)",
            (matter_id, milestone, at, MANUAL_SOURCE, who, _stamp(clock)),
        )



def _ops_rows(sql: str, params: tuple = (), *, db_path: Any = None) -> list[tuple]:
    import ops_db

    with ops_db.connect(db_path) as conn:
        return [tuple(r) for r in conn.execute(sql, params).fetchall()]


def marker_dates(*, db_path: Any = None) -> dict[str, dict[str, str]]:
    rows = _ops_rows("SELECT matter_id, marker, date FROM matter_markers WHERE marker IN ('loa', 'initial_ws_signed') AND date != ''", db_path=db_path)
    out: dict[str, dict[str, str]] = {}
    for matter_id, marker, date in rows:
        out.setdefault(str(matter_id), {})["initial_ws" if marker == "initial_ws_signed" else "loa"] = str(date)
    return out


def marker_links(matter_ids: list[str] | None = None, *, marker: str = "initial_ws_signed", db_path: Any = None) -> dict[str, str]:
    if marker not in ("initial_ws_signed", "loa"):
        raise ValueError("marker must be initial_ws_signed or loa")
    wanted = {str(m) for m in matter_ids} if matter_ids is not None else None
    rows = _ops_rows("SELECT matter_id, web_url FROM matter_markers WHERE marker = ? AND web_url != ''", (marker,), db_path=db_path)
    return {str(m): link for m, url in rows if (wanted is None or str(m) in wanted) and (link := safe_link(url))}


def referral_links() -> dict[str, str]:
    import json

    from onboarding.pipeline import referralpartner_referral as du

    path = du.INTAKE_LOG
    try:
        stat = path.stat()
    except OSError:
        return {}
    cached = _REFERRAL_CACHE.get(str(path))
    if cached and cached[0] == (stat.st_mtime_ns, stat.st_size):
        return cached[1]
    found: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or str(row.get("status") or "") not in du.REFERRAL_STATUSES:
            continue
        matter = str(row.get("matter_id") or "").strip()
        if matter:
            found[matter] = safe_link(row.get("web_url"))
    _REFERRAL_CACHE[str(path)] = ((stat.st_mtime_ns, stat.st_size), found)
    return found


_REFERRAL_CACHE: dict[str, tuple[tuple[int, int], dict[str, str]]] = {}


def _signed_declarations(*, db_path: Any = None) -> dict[str, str]:
    rows = _ops_rows("SELECT matter_id, signed_utc FROM matter_legal_aid WHERE signed_utc != ''", db_path=db_path)
    out = {str(m): str(t) for m, t in rows}
    for matter_id, kinds in documenso_signed.signed_by_matter().items():
        if kinds.get("laa") and matter_id not in out:
            out[matter_id] = kinds["laa"]
    return out


def signing_dates(*, db_path: Any = None) -> dict[str, dict[str, str]]:
    out = marker_dates(db_path=db_path)
    for matter_id, kinds in documenso_signed.signed_by_matter().items():
        mine = out.setdefault(matter_id, {})
        if kinds.get("loa") and not mine.get("loa"):
            mine["loa"] = kinds["loa"]
        if kinds.get("ws") and not mine.get("initial_ws"):
            mine["initial_ws"] = kinds["ws"]
    return out


SOURCE_SOS_RECEIVED = "statement of service received"
SOURCE_SERVICE_EMAIL = "service email to referrer sent"


def sos_received(*, db_path: Any = None) -> dict[str, str]:
    import json

    import ops_db

    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT matter_id, received_utc, match_reasons FROM pipeline_triggers "
            "WHERE kind = 'sos' AND COALESCE(received_utc, '') != '' AND COALESCE(matter_id, '') != '' "
            "ORDER BY received_utc, trigger_id"
        ).fetchall()
    out: dict[str, str] = {}
    for matter_id, received, reasons in rows:
        try:
            parsed = json.loads(reasons or "[]")
        except ValueError:
            parsed = []
        if not ops_db._trigger_void_reason(parsed):
            out.setdefault(str(matter_id), str(received))
    return out


SOURCE_SOS_FILED = "statement of service filed in the matter folder"


def sos_filed_seen(*, db_path: Any = None) -> dict[str, str]:
    try:
        rows = _ops_rows(
            "SELECT matter_id, MIN(modified_utc) FROM matter_sos_seen WHERE is_draft = 0 AND COALESCE(modified_utc, '') != '' GROUP BY matter_id",
            db_path=db_path,
        )
    except Exception:
        return {}
    return {str(m): normalise_time(t) for m, t in rows if normalise_time(t)}


def sos_filed_live(matter_id: str) -> tuple[str, str]:
    from vergil import sos_status

    items = [i for i in sos_status.sos_status(matter_id).get("items") or [] if not i.get("is_draft") and normalise_time(i.get("modified_utc"))]
    if not items:
        return "", ""
    oldest = min(items, key=lambda i: normalise_time(i["modified_utc"]))
    return safe_link(oldest.get("web_url")), normalise_time(oldest["modified_utc"])


def fill_cheap(matter_ids: list[str] | None = None, *, db_path: Any = None) -> int:
    wanted = {str(m) for m in matter_ids} if matter_ids is not None else None
    have = stored_all()
    written = 0
    links = marker_links(matter_ids, db_path=db_path)
    for matter_id, dates in marker_dates(db_path=db_path).items():
        if (wanted is None or matter_id in wanted) and "papers_signed" not in have.get(matter_id, {}) and dates.get("initial_ws"):
            written += record_derived(matter_id, "papers_signed", dates["initial_ws"], "signed witness statement filed", link=links.get(matter_id, ""))
    have = stored_all() if written else have
    for matter_id, kinds in documenso_signed.signed_by_matter().items():
        if (wanted is None or matter_id in wanted) and "papers_signed" not in have.get(matter_id, {}) and kinds.get("ws"):
            written += record_derived(matter_id, "papers_signed", kinds["ws"], SOURCE_DOCUMENSO_WS)
    for matter_id, signed in _signed_declarations(db_path=db_path).items():
        if (wanted is None or matter_id in wanted) and "legal_aid_done" not in have.get(matter_id, {}):
            written += record_derived(matter_id, "legal_aid_done", signed, "signed legal aid declaration received")
    have = stored_all() if written else have
    for matter_id, received in sos_received(db_path=db_path).items():
        if (wanted is None or matter_id in wanted) and "served" not in have.get(matter_id, {}):
            written += record_derived(matter_id, "served", received, SOURCE_SOS_RECEIVED)
    have = stored_all() if written else have
    for matter_id, filed in sos_filed_seen(db_path=db_path).items():
        if (wanted is None or matter_id in wanted) and "served" not in have.get(matter_id, {}):
            written += record_derived(matter_id, "served", filed, SOURCE_SOS_FILED)
    return written


RETIRED_STATEMENT_SUBJECT = "Letter of Authority & Statement for Signature & Approval"


def statement_subjects() -> list[str]:
    from onboarding.pipeline import step_email

    subject, _body = step_email.load_template("loa_signing")
    return [subject, RETIRED_STATEMENT_SUBJECT] if subject != RETIRED_STATEMENT_SUBJECT else [subject]


def first_contact(ctx, *, sent: Callable[..., Any] | None = None) -> str:
    from onboarding.pipeline import court_common as cc

    sent = sent or cc.sent_matching
    if not ctx.email:
        return ""
    times: list[str] = []
    for subject in statement_subjects():
        rows = sent(ctx, ctx.client_name, subject_has=subject, to=ctx.email)
        times += [str(r.get("sentDateTime") or "") for r in rows or [] if r.get("sentDateTime")]
    return min(times) if times else ""


def court_filed(ctx) -> tuple[str, str]:
    from onboarding.pipeline import step_court_email

    sent = step_court_email._sent(ctx)
    if sent and sent.get("sent"):
        return str(sent["sent"]), "court email sent"
    portal = step_court_email.portal_filed(ctx)
    if portal and portal.get("created_utc"):
        return str(portal["created_utc"]), "marked filed through the court portal"
    return "", ""



SEARCH_CAP = 50
SOURCE_FIRST_EMAIL = "first email to the client"
SOURCE_SIGNED_FILED = "signed statement filed"
SOURCE_COURT_EMAIL = "email to the court"
_AUTO_REPLY_PREFIXES = (
    "automatic reply", "auto:", "autoreply", "auto-reply", "auto reply", "out of office",
    "undeliverable", "delivery status notification", "mail delivery",
)


def is_auto_reply(row: dict[str, Any]) -> bool:
    subject = " ".join(str(row.get("subject") or "").lower().split())
    return bool(row.get("isDraft")) or subject.startswith(_AUTO_REPLY_PREFIXES)


def _to_addresses(row: dict[str, Any]) -> set[str]:
    return {str(((r or {}).get("emailAddress") or {}).get("address") or "").strip().lower() for r in row.get("toRecipients") or []}


def _sent_rows(ctx, query: str, search: Callable[..., Any] | None) -> list[dict[str, Any]] | None:
    from onboarding.pipeline import court_common as cc

    try:
        rows = list((search or cc.sent_items)(ctx, query) or [])
    except Exception:
        return None
    return None if len(rows) >= SEARCH_CAP else rows


def _after_joined(row: dict[str, Any], joined: str) -> str:
    sent = normalise_time(row.get("sentDateTime"))
    return sent if sent and joined and sent >= joined else ""


def widened_contacted(ctx, date_joined: str, *, search: Callable[..., Any] | None = None) -> tuple[str, str]:
    address = str(getattr(ctx, "email", "") or "").strip().lower()
    joined = normalise_time(date_joined)
    if not address or "@" not in address or not joined:
        return "", ""
    rows = _sent_rows(ctx, address, search)
    times = [t for r in rows or [] if address in _to_addresses(r) and not is_auto_reply(r) and (t := _after_joined(r, joined))]
    return (min(times), SOURCE_FIRST_EMAIL) if times else ("", "")


def widened_papers_signed(ctx, *, lister: Callable[..., Any] | None = None, signed: Callable[..., bool] | None = None) -> tuple[str, str]:
    item = _signed_ws_item(ctx, lister=lister, signed=signed)
    return (normalise_time(item.get("lastModifiedDateTime")), SOURCE_SIGNED_FILED) if item else ("", "")


def _signed_ws_item(ctx, *, lister: Callable[..., Any] | None = None, signed: Callable[..., bool] | None = None) -> dict[str, Any] | None:
    from onboarding.pipeline import court_common as cc
    from onboarding.pipeline import markers

    wanted = set(cc.finished_name_aliases(cc.signed_ws_name(ctx)))
    lister = lister or cc.listing
    signed = signed or cc.is_signed_pdf_at
    for path in markers.clients_docs_paths(ctx):
        for item in lister(ctx, path) or []:
            if "file" in item and str(item.get("name") or "").lower() in wanted and signed(ctx, path, item) and normalise_time(item.get("lastModifiedDateTime")):
                return item
    return None


SOURCE_LAA_CERT = "certificate in the matter folder"


_OTHER_CERTIFICATES = frozenset({"marriage", "birth", "death", "service", "suitability", "posting", "postage"})


def _certificate_milestone(name: str) -> str | None:
    import re

    low = re.sub(r"[^a-z0-9]+", " ", str(name).lower())
    if "application" in low or "apply for legal aid" in low:
        return None
    words = set(low.split())
    names_legal_aid = "legal aid" in low or bool(words & {"laa", "funding", "determination"})
    if not names_legal_aid and words & _OTHER_CERTIFICATES:
        return None
    if "interim" in low and any(word in low for word in ("certificat", "legal aid", "laa", "determination")):
        return "laa_interim_cert"
    if "certificat" in low:
        return "laa_final_cert"
    return None


def widened_laa_certs(ctx, *, lister: Callable[..., Any] | None = None) -> dict[str, tuple[str, str]]:
    from onboarding.pipeline import court_common as cc

    return {key: (when, SOURCE_LAA_CERT) for key, (when, _item) in _laa_cert_items(ctx, lister=lister).items()}


def _laa_cert_items(ctx, *, lister: Callable[..., Any] | None = None) -> dict[str, tuple[str, dict[str, Any]]]:
    from onboarding.pipeline import court_common as cc

    lister = lister or cc.listing
    found: dict[str, tuple[str, dict[str, Any]]] = {}
    for item in lister(ctx, ctx.folder_path) or []:
        key = _certificate_milestone(item.get("name") or "")
        if key is None or "file" not in item:
            continue
        when = normalise_time(item.get("createdDateTime") or item.get("lastModifiedDateTime"))
        if when and (key not in found or when < found[key][0]):
            found[key] = (when, item)
    return found


SOURCE_LAA_RECEIVED = "legal aid agency confirmed the client's part"
LAA_CLIENT_DONE_SUBJECTS = ("continue your legal aid application", "received your application")
LAA_NOTIFY_SENDER = "apply.for.civil.legal.aid@notifications.service.gov.uk"
LAA_RECEIVED_MAX_AGE_DAYS = 45


def _name_key(text: str) -> str:
    import re

    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


_LAA_AFTER_NAME = {"we", "your", "you"}


def _laa_names_client(row: dict[str, Any], wanted_name: str) -> bool:
    import re

    preview = str(row.get("bodyPreview") or "")
    found = re.search(r"client name:(.*)", preview, re.I | re.S)
    words = re.findall(r"[a-z0-9]+", (found.group(1) if found else "").lower())
    mine = re.findall(r"[a-z0-9]+", str(wanted_name or "").lower())
    if not mine or words[: len(mine)] != mine:
        return False
    return len(words) == len(mine) or words[len(mine)] in _LAA_AFTER_NAME


def widened_laa_received(
    ctx,
    date_joined: str,
    *,
    search: Callable[..., Any] | None = None,
    now: dt.datetime | None = None,
) -> tuple[str, str]:
    from onboarding.pipeline import court_common as cc

    wanted = _name_key(getattr(ctx, "client_name", ""))
    if not wanted:
        return "", ""
    clock = now or dt.datetime.now(dt.timezone.utc)
    floor = max(normalise_time(date_joined), _stamp(clock - dt.timedelta(days=LAA_RECEIVED_MAX_AGE_DAYS)))
    if search is None:
        from graph_mail_safe_ops import search_messages

        def search(c, query):
            return search_messages(cc.mail_client(), query, folder="inbox", top=SEARCH_CAP)

    name = getattr(ctx, "client_name", "")
    try:
        rows = list(search(ctx, f"from:{LAA_NOTIFY_SENDER} {name}") or [])
    except Exception:
        return "", ""
    if len(rows) >= SEARCH_CAP:
        return "", ""
    times = []
    for row in rows:
        sender = str(((row.get("from") or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
        subject = " ".join(str(row.get("subject") or "").lower().replace("’", "'").split())
        when = normalise_time(row.get("receivedDateTime"))
        if sender == LAA_NOTIFY_SENDER and any(x in subject for x in LAA_CLIENT_DONE_SUBJECTS) and when and when >= floor and _laa_names_client(row, name):
            times.append(when)
    return (min(times), SOURCE_LAA_RECEIVED) if times else ("", "")


def _mentions(text: str, needle: str) -> bool:
    import re

    needle = str(needle or "").strip()
    return bool(needle) and re.search(rf"(?<![0-9a-z]){re.escape(needle.lower())}(?![0-9a-z])", str(text).lower()) is not None


def _attachment_names(ctx, message_id: str) -> list[str]:
    from onboarding.pipeline import court_common as cc

    return [str(a.get("name") or "") for a in cc.message_attachments(cc.mail_client(), message_id)] if message_id else []


def widened_filed(
    ctx,
    date_joined: str,
    *,
    court_email: str | None = None,
    search: Callable[..., Any] | None = None,
    attachments: Callable[[Any, str], list[str]] | None = None,
) -> tuple[str, str]:
    if court_email is None:
        from onboarding.matter_court import get_matter_court_email

        court_email = get_matter_court_email(ctx.matter_id, mailbox_search=False)[0]
    court = str(court_email or "").strip().lower()
    joined = normalise_time(date_joined)
    surname = str(getattr(ctx, "surname", "") or "").strip()
    if not court or not joined or not surname:
        return "", ""
    needles = [n for n in (surname, getattr(ctx, "company_reference", ""), ctx.matter_id) if str(n or "").strip()]
    rows = _sent_rows(ctx, surname, search)
    candidates = sorted(
        (sent, i) for i, r in enumerate(rows or [])
        if court in _to_addresses(r) and not is_auto_reply(r) and (sent := _after_joined(r, joined))
    )
    for sent, i in candidates:
        row = rows[i]
        if any(_mentions(row.get("subject") or "", n) for n in needles):
            return sent, SOURCE_COURT_EMAIL
        if row.get("hasAttachments"):
            try:
                names = (attachments or _attachment_names)(ctx, str(row.get("id") or ""))
            except Exception:
                names = []
            if any(_mentions(n, x) for n in names for x in needles):
                return sent, SOURCE_COURT_EMAIL
    return "", ""


def _row_link(row: dict[str, Any]) -> str:
    return safe_link(row.get("webLink"))


def service_emails(ctx, date_joined: str, *, recipient: str | None = None, search: Callable[..., Any] | None = None) -> list[dict[str, Any]]:
    import re

    if recipient is None:
        from onboarding.pipeline import step_serve

        recipient = step_serve.recipient()
    referral_partner = str(recipient or "").strip().lower()
    joined = normalise_time(date_joined)
    surname = str(getattr(ctx, "surname", "") or "").strip()
    if not referral_partner or not joined or not surname:
        return []
    names = ctx.cached("open-client-names", lambda: [str(r.get("client_name") or "") for r in open_matters()])
    if sum(1 for n in names if n.split() and n.split()[-1].lower() == surname.lower()) > 1:
        return []
    out = []
    for row in _sent_rows(ctx, f"{surname} {referral_partner}", search) or []:
        subject = " ".join(str(row.get("subject") or "").split())
        if referral_partner not in _to_addresses(row) or is_auto_reply(row) or not _after_joined(row, joined):
            continue
        if re.match(r"(?i)(re|fw|fwd)\s*:", subject) or not re.search(r"(?i)\bservice\b", subject):
            continue
        ours = re.split(r"(?i)\s-v-\s", subject, maxsplit=1)[0]
        if _mentions(ours, surname):
            out.append(row)
    return sorted(out, key=lambda r: normalise_time(r.get("sentDateTime")))


def derive_link(ctx, milestone: str, when: str, source: str, joined: str = "") -> str:
    from onboarding.pipeline import court_common as cc

    when = normalise_time(when)
    try:
        if milestone == "contacted" and source == "first statement email sent":
            rows = cc.sent_matching(ctx, ctx.client_name, subject_has=statement_subjects(), to=ctx.email) or []
            return next((_row_link(r) for r in rows if normalise_time(r.get("sentDateTime")) == when and _row_link(r)), "")
        if milestone == "contacted" and source == SOURCE_FIRST_EMAIL:
            address = str(getattr(ctx, "email", "") or "").strip().lower()
            rows = _sent_rows(ctx, address, None) or []
            return next((_row_link(r) for r in rows if address in _to_addresses(r) and not is_auto_reply(r) and normalise_time(r.get("sentDateTime")) == when and _row_link(r)), "")
        if milestone == "papers_signed" and source == SOURCE_SIGNED_FILED:
            return safe_link((_signed_ws_item(ctx) or {}).get("webUrl"))
        if milestone == "laa_final_cert" and source == SOURCE_LAA_CERT:
            got = _laa_cert_items(ctx).get("laa_final_cert")
            return safe_link(got[1].get("webUrl")) if got and got[0] == when else ""
        if milestone == "filed" and source == "court email sent":
            from onboarding.pipeline import step_court_email

            sent = step_court_email._sent(ctx) or {}
            return safe_link(sent.get("link")) if normalise_time(sent.get("sent")) == when else ""
        if milestone == "filed" and source == SOURCE_COURT_EMAIL:
            from onboarding.matter_court import get_matter_court_email

            court = str(get_matter_court_email(ctx.matter_id, mailbox_search=False)[0] or "").strip().lower()
            rows = _sent_rows(ctx, str(getattr(ctx, "surname", "") or "").strip(), None) or []
            hits = {_row_link(r) for r in rows if court and court in _to_addresses(r) and not is_auto_reply(r) and normalise_time(r.get("sentDateTime")) == when and _row_link(r)}
            return hits.pop() if len(hits) == 1 else ""
    except Exception:
        return ""
    return ""


def date_joined_of(matter_id: str) -> str:
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT referral_sent_at, source_email_sent_at FROM dbo.matters WHERE matter_id = ?", (matter_id,))
        row = cur.fetchone()
    return str(row[0] or row[1] or "") if row else ""


def fill_live(matter_id: str, *, ctx=None, db_path: Any = None, date_joined: str | None = None) -> int:
    mid = _clean_matter(matter_id)
    written = fill_cheap([mid], db_path=db_path)
    have = stored_all().get(mid, {})
    missing = [k for k in ("contacted", "papers_signed", "filed", "service_requested", "served", "legal_aid_done", "laa_interim_cert", "laa_final_cert") if k not in have]
    if not missing:
        return written
    if ctx is None:
        from onboarding.pipeline import load_context

        try:
            ctx = load_context(mid)
        except Exception:
            return written
    joined = date_joined
    if joined is None:
        try:
            joined = date_joined_of(mid)
        except Exception:
            joined = ""
    if "contacted" in missing:
        try:
            when, source = first_contact(ctx), "first statement email sent"
            if not when:
                when, source = widened_contacted(ctx, joined or "")
            written += record_derived(mid, "contacted", when, source, link=derive_link(ctx, "contacted", when, source, joined or "")) if when else 0
        except Exception:
            pass
    if "papers_signed" in missing:
        try:
            when, source = widened_papers_signed(ctx)
            written += record_derived(mid, "papers_signed", when, source, link=derive_link(ctx, "papers_signed", when, source)) if when else 0
        except Exception:
            pass
    if "legal_aid_done" in missing:
        try:
            when, source = widened_laa_received(ctx, joined or "")
            written += record_derived(mid, "legal_aid_done", when, source) if when else 0
        except Exception:
            pass
    if "laa_interim_cert" in missing or "laa_final_cert" in missing:
        try:
            for key, (when, source) in widened_laa_certs(ctx).items():
                written += record_derived(mid, key, when, source, link=derive_link(ctx, key, when, source)) if key in missing else 0
        except Exception:
            pass
    if "filed" in missing:
        try:
            when, source = court_filed(ctx)
            link = ""
            if not when:
                from mail_intake import court_confirmation

                try:
                    when, source, link, court = court_confirmation.find_with_court(ctx, joined or "")
                except Exception:
                    when, source, link, court = "", "", "", ""
                link = safe_link(link)
                if when and court:
                    court_confirmation.sync_court(str(ctx.matter_id), court)
            if not when:
                when, source = widened_filed(ctx, joined or "")
            link = link or derive_link(ctx, "filed", when, source, joined or "")
            written += record_derived(mid, "filed", when, source, link=link) if when else 0
        except Exception:
            pass
    if "service_requested" in missing and (stored_all().get(mid, {}).get("filed") or {}).get("at_utc"):
        try:
            from onboarding.pipeline import step_serve

            rows = step_serve.sent(ctx) or service_emails(ctx, joined or "")
            when = str(rows[0].get("sentDateTime") or "") if rows else ""
            written += record_derived(mid, "service_requested", when, SOURCE_SERVICE_EMAIL, link=safe_link(_row_link(rows[0]))) if when else 0
        except Exception:
            pass
    if "served" in missing and (stored_all().get(mid, {}).get("filed") or {}).get("at_utc"):
        try:
            link, when = sos_filed_live(mid)
            written += record_derived(mid, "served", when, SOURCE_SOS_FILED, link=link) if when else 0
        except Exception:
            pass
    return written



BACKFILL_KEY = "milestones.backfill_checked"
BACKFILL_LIMIT = 25
RECENT_DAYS = 30
_BACKFILL_MILESTONES = ("contacted", "papers_signed", "filed", "service_requested", "served", "legal_aid_done", "laa_interim_cert", "laa_final_cert")
SERVICE_LOOKBACK_DAYS = 90


def _wants_visit(have: dict[str, dict[str, str]], today: dt.date) -> bool:
    if any(k not in have for k in _BACKFILL_MILESTONES if k not in ("service_requested", "served")):
        return True
    filed = str((have.get("filed") or {}).get("at_utc") or "")[:10]
    try:
        age = (today - dt.date.fromisoformat(filed)).days
    except ValueError:
        return False
    return ("service_requested" not in have or "served" not in have) and 0 <= age <= SERVICE_LOOKBACK_DAYS


def _read_backfill_checked(db_path: Any) -> dict[str, str]:
    import json

    import ops_db

    try:
        raw = ops_db.get_meta(BACKFILL_KEY, db_path=db_path)
        data = json.loads(raw) if raw else {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def backfill(
    limit: int = BACKFILL_LIMIT,
    *,
    now: dt.datetime | None = None,
    db_path: Any = None,
    matters: list[dict[str, str]] | None = None,
) -> dict[str, int]:
    import json

    import ops_db
    from onboarding import pipeline as pl
    from onboarding.pipeline import casework_scans

    clock = now or dt.datetime.now(dt.timezone.utc)
    rows = open_matters() if matters is None else matters
    have = stored_all()
    checked = _read_backfill_checked(db_path)
    cutoff = (clock - dt.timedelta(days=RECENT_DAYS)).astimezone(LONDON).date().isoformat()
    due = sorted(
        ((checked.get(r["matter_id"], ""), r) for r in rows if _wants_visit(have.get(r["matter_id"], {}), clock.date())),
        key=lambda pair: (0 if str(pair[1].get("date_joined") or "")[:10] >= cutoff else 1, pair[0], pair[1]["matter_id"]),
    )
    out = {"visited": 0, "failed": 0, "graph_calls": 0, **{k: 0 for k in _BACKFILL_MILESTONES}}
    with casework_scans._counting_graph_calls() as graph:
        for _last, row in due[: max(0, int(limit))]:
            mid = row["matter_id"]
            checked[mid] = clock.isoformat()
            try:
                ctx = pl.load_context(mid)
                fill_live(mid, ctx=ctx, db_path=db_path, date_joined=row.get("date_joined", ""))
                now_have = stored_all().get(mid, {})
                for key in _BACKFILL_MILESTONES:
                    if key not in have.get(mid, {}) and key in now_have:
                        out[key] += 1
                out["visited"] += 1
            except Exception as exc:
                out["failed"] += 1
                print(f"Milestone backfill: a matter could not be read ({type(exc).__name__})", file=sys.stderr)
    out["graph_calls"] = graph["calls"]
    from onboarding.pipeline import sent_watch

    try:
        out["sent_watch_stopped"] = sent_watch.sweep_stale(clock, db_path=db_path)["stopped"]
    except Exception as exc:
        print(f"Sent-watch sweep failed ({type(exc).__name__})", file=sys.stderr)
    from onboarding.pipeline import troubleshooter

    troubleshooter.watch_sends(clock, db_path=db_path)
    try:
        from todos import court_chase_auto

        court_chase_auto.withdraw_pass(db_path)
    except Exception as exc:
        print(f"Court chaser withdrawal failed ({type(exc).__name__})", file=sys.stderr)
    try:
        ops_db.set_meta(BACKFILL_KEY, json.dumps(checked), db_path=db_path)
    except Exception as exc:
        print(f"Milestone backfill times not saved: {type(exc).__name__}", file=sys.stderr)
    return out



def open_matters(include_dropped: bool = False, include_closed: bool = False) -> list[dict[str, Any]]:
    from onboarding import client_removal

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT matter_id, canonical_name, referral_sent_at, source_email_sent_at, closed_at, primary_person_id FROM dbo.matters "
            "ORDER BY matter_id DESC"
        )
        rows = cur.fetchall()
    dropped: set[str] = set()
    if include_dropped:
        from onboarding.pipeline import board_sink

        dropped = board_sink.dropped_ids()
    closed_too = include_closed
    hidden = client_removal.hidden_ids(None)
    out = [
        {
            "matter_id": str(r[0]),
            "client_name": str(r[1] or ""),
            "date_joined": str(r[2] or r[3] or ""),
            "_closed": r[4] is not None,
            "person": str(r[5] or ""),
            "left": r[4] is not None,
        }
        for r in rows
        if str(r[0]) not in hidden and (r[4] is None or closed_too or str(r[0]) in dropped)
    ]
    if include_dropped:
        from onboarding.pipeline import board_sink

        repeats = board_sink.repeat_referrals(out) | board_sink.ended_beside_open(out)
        out = [r for r in out if not (r["_closed"] and r["matter_id"] in repeats)]
    return [{**{k: v for k, v in r.items() if k not in ("_closed", "person", "left")}, **({"concluded": r["_closed"]} if include_closed else {})} for r in out]


def book_of(folder: Any) -> str:
    from onboarding import pipeline

    relative = pipeline.live_path(str(folder or ""))[len(pipeline.LIVE_BASE) + 1 :]
    return relative.split("/")[0].strip()


def _filter_facts(ids: list[str]) -> dict[str, dict[str, Any]]:
    import matter_orders

    folders: dict[str, str] = {}
    orders: dict[str, Any] = {}
    try:
        orders = matter_orders.resolve_many(ids)
    except Exception:
        orders = {}
    digits = [int(i) for i in ids if i.isdigit()]
    if digits:
        try:
            with clientdb_sql.get_connection() as conn:
                cur = conn.cursor()
                marks = ",".join("?" for _ in digits)
                cur.execute(f"SELECT matter_id, live_matter_folder FROM matters WHERE matter_id IN ({marks})", tuple(digits))
                folders = {str(r[0]): str(r[1] or "") for r in cur.fetchall()}
        except Exception:
            folders = {}
    return {
        i: {"order_codes": list(orders[i].codes) if i in orders else [], "book": book_of(folders.get(i, ""))}
        for i in ids
    }


def _phones(ids: list[str]) -> dict[str, str]:
    digits = [int(i) for i in ids if i.isdigit()]
    if not digits:
        return {}
    try:
        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            marks = ",".join("?" for _ in digits)
            cur.execute(
                "SELECT m.matter_id, p.phone_primary FROM matters m JOIN people p ON p.person_id = m.primary_person_id "
                f"WHERE m.matter_id IN ({marks})",
                tuple(digits),
            )
            return {str(r[0]): str(r[1]).strip() for r in cur.fetchall() if str(r[1] or "").strip()}
    except Exception:
        return {}


def _day(value: Any) -> str:
    return str(value or "").strip()[:10]


def imply(item: dict[str, Any]) -> list[str]:
    mine = item.setdefault("milestones", {})
    implied: list[str] = []

    def fill(slot: dict[str, Any], key: str, day: str, label: str) -> None:
        if day and not slot.get(key):
            slot[key] = day
            implied.append(label)

    fill(mine, "legal_aid_done", _day(mine.get("laa_final_cert")), "legal_aid_done")
    fill(mine, "service_requested", _day(mine.get("served")), "service_requested")
    filed = _day(mine.get("filed"))
    if not (item.get("initial_ws") or mine.get("papers_signed")):
        fill(mine, "papers_signed", filed, "papers_signed")
    fill(item, "loa", filed, "loa")
    proofs = [_day(v) for v in (item.get("loa"), item.get("initial_ws"), mine.get("papers_signed"), mine.get("legal_aid_done"), mine.get("filed")) if _day(v)]
    if proofs:
        fill(mine, "contacted", min(proofs), "contacted")
    item["implied"] = implied
    return implied


def _nudges_waiting(matter_ids: list[str], *, db_path: Any = None) -> dict[str, dict[str, Any]]:
    try:
        from todos import client_nudge

        return client_nudge.waiting_for(matter_ids, db_path=db_path)
    except Exception:
        return {}


def board(*, matters: list[dict[str, str]] | None = None, db_path: Any = None, include_closed: bool = False) -> dict[str, Any]:
    rows = open_matters(include_dropped=True, include_closed=include_closed) if matters is None else matters
    fill_cheap([r["matter_id"] for r in rows], db_path=db_path)
    have = stored_all()
    dates = signing_dates(db_path=db_path)
    facts = _filter_facts([r["matter_id"] for r in rows])
    from onboarding.pipeline import wetransfer_gate

    waiting = wetransfer_gate.pending_matters([r["matter_id"] for r in rows], db_path=db_path)
    nudges = _nudges_waiting([r["matter_id"] for r in rows], db_path=db_path)
    phones = _phones([str(r["matter_id"]) for r in rows])
    from onboarding.pipeline import portal_courts

    at_portal = portal_courts.portal_matters([str(r["matter_id"]) for r in rows])
    ids = [str(r["matter_id"]) for r in rows]
    try:
        ws_links = marker_links(ids, db_path=db_path)
    except Exception:
        ws_links = {}
    try:
        loa_links = marker_links(ids, marker="loa", db_path=db_path)
    except Exception:
        loa_links = {}
    try:
        referred_links = referral_links()
    except Exception:
        referred_links = {}
    items = []
    for r in rows:
        mid = r["matter_id"]
        mine = have.get(mid, {})
        item = {
            **r,
            "wetransfer_pending": str(mid) in waiting,
            "portal_court": str(mid) in at_portal,
            **facts.get(mid, {"order_codes": [], "book": ""}),
            "loa": dates.get(mid, {}).get("loa", ""),
            "initial_ws": dates.get(mid, {}).get("initial_ws", ""),
            "milestones": {k: mine.get(k, {}).get("at_utc", "") for k in KEYS},
        }
        imply(item)
        mine_links = {
            "referred": referred_links.get(mid, "") if item.get("date_joined") else "",
            "contacted": mine.get("contacted", {}).get("link", "") if item["milestones"].get("contacted") and "contacted" not in item["implied"] else "",
            "initial_ws": (ws_links.get(mid) or mine.get("papers_signed", {}).get("link", "")) if item.get("initial_ws") else "",
            "filed": mine.get("filed", {}).get("link", "") if item["milestones"].get("filed") else "",
            "laa_final_cert": mine.get("laa_final_cert", {}).get("link", "") if item["milestones"].get("laa_final_cert") else "",
            "service_requested": mine.get("service_requested", {}).get("link", "") if item["milestones"].get("service_requested") and "service_requested" not in item["implied"] else "",
            "loa": loa_links.get(mid, "") if item.get("loa") else "",
            "served": mine.get("served", {}).get("link", "") if item["milestones"].get("served") and "served" not in item["implied"] else "",
            "laa_signed": mine.get("legal_aid_done", {}).get("link", "") if item["milestones"].get("legal_aid_done") and "legal_aid_done" not in item["implied"] else "",
            "laa_interim_cert": mine.get("laa_interim_cert", {}).get("link", "") if item["milestones"].get("laa_interim_cert") else "",
        }
        item["links"] = {k: safe_link(v) for k, v in mine_links.items() if safe_link(v)}
        if mid in nudges:
            item["nudge"] = nudges[mid]
            if str(mid) in phones:
                item["phone"] = phones[str(mid)]
        items.append(item)
    from onboarding.pipeline import board_sink

    sunk = board_sink.sunk_ids(db_path=db_path) | board_sink.left_ids(ids, db_path=db_path)
    if sunk:
        items.sort(key=lambda i: str(i["matter_id"]) in sunk)
    return {"columns": [{"key": k, "label": label} for k, label in MILESTONES], "items": items}


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Show or fill a matter's milestones (reads Sent Items with --live).")
    parser.add_argument("matter_id")
    parser.add_argument("--live", action="store_true", help="also search Sent Items for contacted and filed")
    args = parser.parse_args()
    if args.live:
        fill_live(args.matter_id)
    else:
        fill_cheap([args.matter_id])
    print(json.dumps(stored(args.matter_id), indent=2))
