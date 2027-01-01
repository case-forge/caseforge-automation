from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import importlib
import itertools
import json
import re
import sys
import threading
import uuid
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TOOLS_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT_DIR = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import actor_kind
import firm_profile
import matter_orders
import ops_db
import retry_policy
from documents.order_text_case import normalise_order_text

MODES = ("manual", "auto")
DEFAULT_MODE = "manual"
LIVE_BASE = firm_profile.load_profile().library_root

STEPS: list[tuple[str, str, str]] = [
    ("record", "Client logged to database", "onboarding.pipeline.step_record"),
    ("folder", "Client folders generated", "onboarding.pipeline.step_folder"),
    ("statement", "Witness statement drafted", "onboarding.pipeline.step_statement"),
    ("email", "Witness statement sent to client", "onboarding.pipeline.step_email"),
    ("amend", "Client's changes to the statement, amended for approval", "onboarding.pipeline.step_amend"),
    ("ws_sign", "Approved statement sent for signature, drafted", "onboarding.pipeline.ws_signing"),
    ("court_pack", "Court pack ready: Notice of Acting, draft orders, forms", "onboarding.pipeline.step_court_pack"),
    ("court_email", "Application emailed to the court (drafted once)", "onboarding.pipeline.step_court_email"),
    ("court_reply", "Court's reply filed", "onboarding.pipeline.step_court_reply"),
    ("client_papers", "Court's papers and hearing date to the client, drafted", "onboarding.pipeline.step_client_papers"),
    ("serve", f"Papers to {firm_profile.load_profile().process_server.name or 'the process server'} for service, drafted", "onboarding.pipeline.step_serve"),
    ("book_counsel", "Counsel requested from chambers (per hearing)", "onboarding.pipeline.step_book_counsel"),
    ("bundle", "Hearing bundle built (per hearing)", "onboarding.pipeline.step_bundle"),
    ("serve_other", "Service on someone else (optional), drafted", "onboarding.pipeline.step_serve_other"),
    ("sos_received", "Statement of service filed", "onboarding.pipeline.step_sos_received"),
    ("sos_to_court", "Statement of service to the court, drafted", "onboarding.pipeline.step_sos_to_court"),
    ("ccl", "Client care letter drafted, ready to send", "onboarding.pipeline.step_ccl"),
    ("brief", "Brief to Counsel drafted (per hearing)", "onboarding.pipeline.step_brief"),
    ("mid_letter", "Court outcome letter drafted (per hearing)", "onboarding.pipeline.step_mid_letter"),
    ("closing_letter", "Closing client care letter drafted", "onboarding.pipeline.step_closing_letter"),
]
STEP_NUMBERS: dict[str, int] = {}


def step_numbers(steps: list[tuple[str, str, str]] | None = None) -> dict[str, int]:
    return {key: index for index, (key, _label, _module) in enumerate(STEPS if steps is None else steps)}


STEP_NUMBERS.update(step_numbers())


def step_number(key: str) -> int:
    return STEP_NUMBERS[key]


def step_ref(key: str) -> str:
    return f"step {STEP_NUMBERS[key]}"


def step_refs(*keys: str) -> str:
    numbers = [str(STEP_NUMBERS[k]) for k in keys]
    return ("steps " if len(numbers) > 1 else "step ") + (", ".join(numbers[:-1]) + " and " + numbers[-1] if len(numbers) > 1 else numbers[0])


_STEP_TOKEN_RE = re.compile(r"\{step:([a-z_]+)\}")


def expand_steps(text: str) -> str:
    return _STEP_TOKEN_RE.sub(lambda m: step_ref(m.group(1)), text)


def step_span(first: str, last: str) -> str:
    return f"steps {STEP_NUMBERS[first]} to {STEP_NUMBERS[last]}"


AUTO_STEPS = (
    "record",
    "folder",
    "statement",
    "email",
    "amend",
    "ws_sign",
    "court_pack",
    "court_email",
    "court_reply",
    "client_papers",
    "serve",
    "book_counsel",
    "bundle",
    "ccl",
    "sos_received",
    "sos_to_court",
    "brief",
    "mid_letter",
    "closing_letter",
)
FALLBACK_STEPS = ("ws_sign",)
SKIPPABLE_STEPS = ("amend", "ws_sign", "bundle")
AUTO_NEEDS: dict[str, tuple[str, ...]] = {
    "record": (),
    "folder": ("record",),
    "statement": ("folder",),
    "email": ("statement",),
    "amend": ("email",),
    "ws_sign": ("amend",),
    "court_pack": ("ws_sign",),
    "court_email": ("court_pack",),
    "court_reply": ("court_email",),
    "client_papers": ("court_reply",),
    "book_counsel": ("court_reply",),
    "bundle": ("court_reply",),
    "ccl": ("court_email",),
    "serve": ("court_reply",),
    "sos_received": ("serve",),
    "sos_to_court": ("sos_received",),
    "brief": ("court_reply",),
    "mid_letter": ("court_reply",),
    "closing_letter": ("mid_letter",),
}


def auto_order(needs: dict[str, tuple[str, ...]] | None = None, line: tuple[str, ...] = AUTO_STEPS) -> tuple[str, ...]:
    needs = AUTO_NEEDS if needs is None else needs
    unknown = {n for wants in needs.values() for n in wants if n not in needs} | (set(needs) ^ set(line))
    if unknown:
        raise ValueError(f"auto needs name steps outside the chain: {sorted(unknown)}")
    order: list[str] = []
    left = list(line)
    while left:
        ready = next((k for k in left if all(n in order for n in needs[k])), None)
        if ready is None:
            raise ValueError(f"auto needs have a cycle among: {left}")
        order.append(ready)
        left.remove(ready)
    return tuple(order)


AUTO_ORDER = auto_order()
INDEPENDENT_STEPS = ("client_papers", "serve", "book_counsel", "ccl")
DRAFT_STEPS = ("email", "ws_sign", "court_email", "client_papers", "serve", "ccl", "brief", "sos_to_court", "book_counsel", "mid_letter", "closing_letter")
REPEAT_STEPS: tuple[str, ...] = (
    "court_reply",
    "serve_other",
    "sos_received",
    "sos_to_court",
    "book_counsel",
    "bundle",
    "brief",
    "mid_letter",
)
STEP_INFO: dict[str, dict[str, str]] = {
    "record": {"waits_on": "the matter in caseforge-clientdb", "actor": "case flow"},
    "folder": {"waits_on": "{step:record}; the fetch sub-stage also the referrer referral email the intake logged", "actor": "case flow"},
    "statement": {"waits_on": "the client's own statement in Preliminary Docs", "actor": "case flow"},
    "email": {"waits_on": "WS.SURNAME.docx and the client's email", "actor": "case flow, then you to send"},
    "amend": {"waits_on": "the client's reply to the draft statement recorded as amend", "actor": "case flow, then you to send; you to look at a round the checks do not clear"},
    "ws_sign": {"waits_on": "nothing by default (the client signs the statement envelope sent with the draft); a client who approved by reply with no signing envelope", "actor": "you to press, case flow to draft, you to send"},
    "court_pack": {"waits_on": "the signed WS.SURNAME.pdf in Client's-Docs", "actor": "case flow, then you to finish and print the forms"},
    "court_email": {"waits_on": "the finished forms and a confirmed court", "actor": "case flow, then you to send"},
    "court_reply": {"waits_on": "a court_reply trigger from the mail classifier", "actor": "case flow"},
    "client_papers": {"waits_on": "the court's reply filed ({step:court_reply}) and a hearing folder with its date", "actor": "case flow, then you to send"},
    "serve": {"waits_on": "the court's reply filed ({step:court_reply})", "actor": "case flow, then you to send"},
    "serve_other": {"waits_on": "a recipient a person adds", "actor": "you to add, case flow to draft, you to send"},
    "sos_received": {"waits_on": "an sos trigger from the mail classifier", "actor": "case flow"},
    "sos_to_court": {"waits_on": "a statement of service filed ({step:sos_received}) and the court email", "actor": "case flow, then you to send"},
    "bundle": {"waits_on": "a hearing listed with a date", "actor": "case flow to build, you to review"},
    "ccl": {"waits_on": "the first court order ({step:court_reply}), or 3 working days after the court email is sent", "actor": "case flow, then you to send"},
    "brief": {"waits_on": "a hearing listed with a date (counsel TBC until booked)", "actor": "case flow, then you to fill and send"},
    "book_counsel": {"waits_on": "an upcoming hearing with no counsel; chambers recorded or the nearest from the omni-list", "actor": "case flow, then you to send and record counsel"},
    "mid_letter": {"waits_on": "a past hearing and the court's order filed", "actor": "case flow, then you to review and send"},
    "closing_letter": {"waits_on": "the final hearing and its order filed", "actor": "case flow, then you to review and send"},
}
NOT_NEEDED = "not_needed"
STATUSES = ("done", "todo", "attention", "blocked", "unknown", NOT_NEEDED)
STEP_RESET = "reset"
ACTOR_YOU, ACTOR_FLOW = "you", "case flow"
ACTORS = (ACTOR_YOU, ACTOR_FLOW, "")
WAITING, HELD = "waiting", "held"
STARTED = "started"
WAITING_PREFIX = "Waiting for a person: "
SKIPPED_PREFIX = "Auto mode skipped this client: "
NO_AUTO_SINCE = "auto mode has no recorded switch-on time (auto_since), so it runs for nobody until one is set."
OPENED_BEFORE_AUTO ="this client was opened before auto mode was last switched on, so auto leaves them to a person."
NOT_IN_SYNC = "this client was set to Auto by hand but is not in sync with Case flow ({why}): run the sync scan, fix or accept it, and auto picks them up."
HELD_SUMMARY = "Held: auto-draft hold is on"


def step_registry() -> list[dict[str, Any]]:
    labels = {key: label for key, label, _mod in STEPS}
    order = list(AUTO_STEPS) + sorted((k for k in labels if k not in AUTO_STEPS), key=lambda k: STEP_NUMBERS.get(k, 99))
    return [
        {
            "number": STEP_NUMBERS.get(key),
            "key": key,
            "label": labels[key],
            "actor": STEP_INFO.get(key, {}).get("actor", ""),
            "waits_on": expand_steps(STEP_INFO.get(key, {}).get("waits_on", "")),
            "repeats": key in REPEAT_STEPS,
            "optional": key not in AUTO_STEPS or key in FALLBACK_STEPS,
            "skippable": key not in AUTO_STEPS or key in SKIPPABLE_STEPS,
            "needs": list(AUTO_NEEDS.get(key, ())),
            "drafts": key in DRAFT_STEPS,
        }
        for key in order
    ]


_CACHE_LOCKS_GUARD = threading.Lock()
TOKEN_TTL_SECONDS = 600.0
_TOKEN: dict[str, Any] = {}
_TOKEN_LOCK = threading.Lock()


def shared_token() -> str:
    import time

    import graph_files

    with _TOKEN_LOCK:
        if _TOKEN and _TOKEN["source"] is graph_files.token and time.monotonic() - _TOKEN["at"] < TOKEN_TTL_SECONDS:
            return _TOKEN["value"]
        source = graph_files.token
        value = source()
        _TOKEN.update(at=time.monotonic(), value=value, source=source)
        return value


def forget_token() -> None:
    with _TOKEN_LOCK:
        _TOKEN.clear()


class PipelineError(RuntimeError):
    pass


def result(status: str, summary: str, detail: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    return {"status": status, "summary": summary, "detail": list(detail or []), **extra}


@dataclasses.dataclass
class Context:

    matter_id: str
    client_name: str
    surname: str
    folder_path: str
    order_text: str = ""
    company_reference: str = ""
    email: str = ""
    address: str = ""
    postcode: str = ""
    respondent: str = ""
    closed: bool = False
    has_c8: bool = False
    created_utc: str = ""
    order_tags: str = ""
    order_rows: tuple[str, ...] = ()
    _cache: dict[str, Any] = dataclasses.field(default_factory=dict)

    @property
    def order_info(self) -> "matter_orders.MatterOrders":
        return matter_orders.resolve_orders(self.order_text, self.order_tags, self.order_rows)

    @property
    def parent_path(self) -> str:
        return self.folder_path.rsplit("/", 1)[0] if "/" in self.folder_path else ""

    @property
    def folder_name(self) -> str:
        return self.folder_path.rsplit("/", 1)[-1]

    @property
    def book(self) -> str:
        return self.parent_path.rsplit("/", 1)[-1]

    def token(self) -> str:
        return self.cached("graph-token", shared_token)

    def cached(self, key: str, make):
        with _CACHE_LOCKS_GUARD:
            lock = self._cache.setdefault(f"__lock__:{key}", threading.Lock())
        with lock:
            if key not in self._cache:
                self._cache[key] = make()
            return self._cache[key]


_COUNTRY_TAIL_RE = re.compile(r"[,\s]+(?:UK|U\.K\.|United Kingdom|Great Britain|GB|England)\s*$", re.I)


def clean_address(value: str) -> str:
    text = re.sub(r"\s+", " ", str(value or "").replace("\n", ", ")).strip(" ,")
    while _COUNTRY_TAIL_RE.search(text):
        text = _COUNTRY_TAIL_RE.sub("", text).strip(" ,")
    return text


def surname_of(name: str) -> str:
    plain = re.sub(r"\([^)]*\)?", " ", str(name or ""))
    parts = [p for p in re.split(r"\s+", plain.strip()) if p]
    return parts[-1].upper() if parts else ""


def open_matter_ids() -> list[str]:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT matter_id FROM dbo.matters WHERE closed_at IS NULL AND live_matter_folder IS NOT NULL AND live_matter_folder <> '' ORDER BY matter_id")
        return [str(r[0]) for r in cur.fetchall()]


def load_context(matter_id: str) -> Context:
    import clientdb_sql

    mid = str(matter_id or "").strip()
    if not mid.isdigit():
        raise PipelineError("matter_id must be a matter number")
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT m.canonical_name, m.live_matter_folder, m.order_requested_text, m.company_reference, m.closed_at, m.has_c8, "
            "p.email_primary, p.address_text, p.address_postcode, m.created_utc, "
            "p.address_line1, p.address_line2, p.address_line3, p.address_line4 "
            "FROM dbo.matters m LEFT JOIN dbo.people p ON p.person_id = m.primary_person_id WHERE m.matter_id = ?",
            (int(mid),),
        )
        row = cur.fetchone()
        if not row:
            raise PipelineError(f"no such matter: {mid}")
        cur.execute("SELECT display_name FROM dbo.matter_parties WHERE matter_id = ? AND LOWER(role) = 'respondent'", (int(mid),))
        resp = cur.fetchone()
    name, folder, order_text, ref, closed, has_c8, email, address, postcode, created, *lines = tuple(row)
    if not str(address or "").strip():
        address = ", ".join(str(v).strip() for v in [*lines, postcode] if str(v or "").strip())
    folder = ops_db.normalise_graph_path(str(folder or ""))
    order_tags, order_rows = matter_orders.load_structured(mid)
    return Context(
        matter_id=mid,
        client_name=str(name or ""),
        surname=surname_of(str(name or "")),
        folder_path=folder,
        order_text=normalise_order_text(order_text),
        company_reference=str(ref or ""),
        email=str(email or "").strip(),
        address=clean_address(str(address or "")),
        postcode=str(postcode or "").strip(),
        respondent=str((resp[0] if resp else "") or "").strip(),
        closed=bool(closed),
        has_c8=bool(has_c8),
        created_utc=str(created or ""),
        order_tags=order_tags,
        order_rows=order_rows,
    )




def get_mode(*, db_path: str | Path | None = None) -> str:
    with ops_db.connect(db_path) as conn:
        row = conn.execute("SELECT value FROM pipeline_settings WHERE key = 'mode'").fetchone()
    return row[0] if row and row[0] in MODES else DEFAULT_MODE


def mode_stamp(*, db_path: str | Path | None = None) -> dict[str, str]:
    with ops_db.connect(db_path) as conn:
        row = conn.execute("SELECT updated_by, updated_utc FROM pipeline_settings WHERE key = 'mode'").fetchone()
    return {"by": str(row[0] or ""), "at": str(row[1] or "")} if row else {"by": "", "at": ""}


AUTO_SINCE_KEY = "auto_since"


def auto_switched_on(*, db_path: str | Path | None = None) -> str:
    with ops_db.connect(db_path) as conn:
        rows = dict(
            (r[0], r[1])
            for r in conn.execute("SELECT key, value FROM pipeline_settings WHERE key IN ('mode', ?)", (AUTO_SINCE_KEY,))
        )
    return str(rows.get(AUTO_SINCE_KEY) or "") if rows.get("mode") == "auto" else ""


def mark_auto_since(by: str, *, db_path: str | Path | None = None) -> str:
    if not str(by or "").strip():
        raise PipelineError("type your name first")
    now = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO pipeline_settings (key, value, updated_by, updated_utc) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_by = excluded.updated_by, updated_utc = excluded.updated_utc",
            (AUTO_SINCE_KEY, now, by.strip()[:80], now),
        )
        conn.execute(
            "INSERT INTO pipeline_events (event_id, matter_id, step, status, summary, by_name, mode, created_utc, actor_kind) "
            "VALUES (?, '', 'mode', 'info', ?, ?, ?, ?, ?)",
            (uuid.uuid4().hex, f"Auto cut-off set to {now}", by.strip()[:80], "auto", now, actor_kind.resolve(by)),
        )
        conn.commit()
    return now


def _as_utc(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        moment = value
    else:
        try:
            moment = dt.datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)


def opened_after_auto_on(ctx: Context, *, db_path: str | Path | None = None) -> bool:
    opened, since = _as_utc(ctx.created_utc), _as_utc(auto_switched_on(db_path=db_path))
    return bool(opened and since and opened > since)


def set_mode(mode: str, by: str, *, db_path: str | Path | None = None) -> str:
    if mode not in MODES:
        raise PipelineError("mode must be manual or auto")
    if not str(by or "").strip():
        raise PipelineError("type your name first")
    now = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        before = conn.execute("SELECT value FROM pipeline_settings WHERE key = 'mode'").fetchone()
        upsert = (
            "INSERT INTO pipeline_settings (key, value, updated_by, updated_utc) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_by = excluded.updated_by, updated_utc = excluded.updated_utc"
        )
        conn.execute(upsert, ("mode", mode, by.strip()[:80], now))
        if mode == "auto" and not (before and before[0] == "auto"):
            conn.execute(upsert, (AUTO_SINCE_KEY, now, by.strip()[:80], now))
        conn.execute(
            "INSERT INTO pipeline_events (event_id, matter_id, step, status, summary, by_name, mode, created_utc, actor_kind) "
            "VALUES (?, '', 'mode', 'info', ?, ?, ?, ?, ?)",
            (uuid.uuid4().hex, f"Mode set to {mode}", by.strip()[:80], mode, now, actor_kind.resolve(by)),
        )
        conn.commit()
    forget_cached()
    _sync_sends(None, db_path=db_path)
    return mode


SYNC_SENDS_IN_BACKGROUND = True


def _sync_sends(matter_id: str | None, *, db_path: str | Path | None = None) -> None:

    def work() -> None:
        try:
            from onboarding.pipeline import send_gate

            send_gate.sync_matter(matter_id, db_path=db_path) if matter_id else send_gate.sync_all(db_path=db_path)
        except Exception:
            pass

    if SYNC_SENDS_IN_BACKGROUND:
        import threading

        threading.Thread(target=work, name="send-sync", daemon=True).start()
    else:
        work()



INHERIT = "inherit"
MATTER_SETTINGS = (INHERIT, "auto", "manual")
UNREADABLE = "unreadable"


def _matter_number(matter_id: str) -> str:
    mid = str(matter_id or "").strip()
    if not mid.isdigit():
        raise PipelineError("matter_id must be a matter number")
    return mid


def matter_setting(matter_id: str, *, db_path: str | Path | None = None) -> dict[str, str]:
    try:
        with ops_db.connect(db_path) as conn:
            row = conn.execute(
                "SELECT setting, set_by, set_utc FROM pipeline_matter_mode WHERE matter_id = ?", (str(matter_id).strip(),)
            ).fetchone()
    except Exception:
        return {"setting": UNREADABLE, "by": "", "at": ""}
    if not row:
        return {"setting": INHERIT, "by": "", "at": ""}
    setting = row[0] if row[0] in MATTER_SETTINGS else UNREADABLE
    return {"setting": setting, "by": str(row[1] or ""), "at": str(row[2] or "")}


def person_pressed(matter_id: str, by: str, step: str = "", *, db_path: str | Path | None = None) -> bool:
    try:
        mid = _matter_number(matter_id)
        if not str(by or "").strip() or step in READ_ONLY_STEPS or effective_mode(mid, db_path=db_path) != "auto":
            return False
        from onboarding.pipeline import blockers

        blockers.record(mid, step or "other", blockers.PERSON_PRESSED, "a person pressed the button on a client on Auto", by, db_path=db_path)
        return True
    except Exception:
        return False


def effective_mode(matter_id: str, *, db_path: str | Path | None = None, own: str | None = None) -> str:
    try:
        from onboarding import client_removal

        if client_removal.is_hidden(matter_id, db_path=db_path):
            return "manual"
    except Exception:
        return "manual"
    own = matter_setting(matter_id, db_path=db_path)["setting"] if own is None else own
    if own in MODES:
        return own
    if own != INHERIT:
        return "manual"
    return get_mode(db_path=db_path)


def effective_modes(matter_ids: Any, *, db_path: str | Path | None = None) -> dict[str, str]:
    ids = sorted({str(m).strip() for m in matter_ids})
    if not ids:
        return {}
    try:
        from onboarding import client_removal

        hidden = client_removal.hidden_ids(db_path)
        with ops_db.connect(db_path) as conn:
            own_by_matter = {str(r[0]).strip(): r[1] for r in conn.execute("SELECT matter_id, setting FROM pipeline_matter_mode").fetchall()}
        firm = get_mode(db_path=db_path)
    except Exception:
        return dict.fromkeys(ids, "manual")
    out: dict[str, str] = {}
    for mid in ids:
        if mid in hidden:
            out[mid] = "manual"
            continue
        own = own_by_matter.get(mid, INHERIT)
        if own not in MATTER_SETTINGS:
            own = UNREADABLE
        out[mid] = own if own in MODES else (firm if own == INHERIT else "manual")
    return out


def set_matter_setting(matter_id: str, setting: str, by: str, *, db_path: str | Path | None = None) -> dict[str, str]:
    mid = _matter_number(matter_id)
    if setting not in MATTER_SETTINGS:
        raise PipelineError("the client's setting must be inherit, auto or manual")
    who = str(by or "").strip()[:80]
    if not who:
        raise PipelineError("type your name first")
    now = ops_db.utc_now_z()
    words = {INHERIT: "follows the firm-wide mode", "auto": "is on Auto", "manual": "is on Manual"}[setting]
    mode_now = effective_mode(mid, db_path=db_path, own=setting)
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO pipeline_matter_mode (matter_id, setting, set_by, set_utc) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(matter_id) DO UPDATE SET setting = excluded.setting, set_by = excluded.set_by, set_utc = excluded.set_utc",
            (mid, setting, who, now),
        )
        ops_db.log_pipeline_event(
            conn, matter_id=mid, step="mode", status="info", summary=f"This client {words}, set by {who}.", by=who,
            mode=mode_now,
        )
        conn.commit()
    forget_cached(mid)
    if mode_now == "auto":
        imply_earlier_steps(mid, db_path=db_path)
    _sync_sends(mid, db_path=db_path)
    return matter_setting(mid, db_path=db_path)


def matters_set_to(*, db_path: str | Path | None = None) -> dict[str, str]:
    with ops_db.connect(db_path) as conn:
        rows = conn.execute("SELECT matter_id, setting FROM pipeline_matter_mode WHERE setting <> ?", (INHERIT,)).fetchall()
    return {str(r[0]): (r[1] if r[1] in MODES else UNREADABLE) for r in rows}




def log_event(
    matter_id: str,
    step: str,
    status: str,
    summary: str,
    by: str,
    mode: str,
    *,
    db_path: str | Path | None = None,
    instance: str = "",
    links: list[dict[str, str]] | None = None,
    kind: str = "",
) -> None:
    with ops_db.connect(db_path) as conn:
        ops_db.log_pipeline_event(
            conn, matter_id=str(matter_id), step=step, status=status, summary=summary, by=by, mode=mode, instance=instance, links=links,
            kind=kind,
        )
        conn.commit()


RUN_LINKS = "run-links"


def note_link(ctx: "Context", label: str, url: str) -> None:
    if str(url or "").startswith("https://"):
        ctx._cache.setdefault(RUN_LINKS, []).append({"label": str(label or "Open"), "url": str(url)})


def reset(matter_id: str, by: str, *, db_path: str | Path | None = None) -> None:
    if not str(by or "").strip():
        raise PipelineError("type your name first")
    log_event(str(matter_id), "reset", "info", "Earlier runs forgotten for a fresh start", by, get_mode(db_path=db_path), db_path=db_path)
    forget_done(str(matter_id), db_path=db_path)
    forget_cached(matter_id)




def whole_view(view: Any, key: str = "") -> bool:
    return (
        isinstance(view, dict)
        and bool(str(view.get("key") or "")) and (not key or view.get("key") == key)
        and view.get("status") in STATUSES
        and bool(str(view.get("summary") or "").strip())
    )


FOLDER_STEP = "folder"
LEGACY_FOLDER_STEPS = ("folders", "fetch", "unpack")


def canonical_step(step: str) -> str:
    return FOLDER_STEP if step in LEGACY_FOLDER_STEPS else step


def folded_done(done: dict[str, Any], fetch_unfinished: bool) -> bool:
    return FOLDER_STEP not in done and "folders" in done and "unpack" in done and ("fetch" in done or not fetch_unfinished)


def fetch_unfinished_matters(matter_ids: list[str], *, db_path: str | Path | None = None) -> set[str]:
    out: set[str] = set()
    with ops_db.connect(db_path) as conn:
        for start in range(0, len(matter_ids), 400):
            chunk = matter_ids[start : start + 400]
            marks = ", ".join("?" for _ in chunk)
            rows = conn.execute(f"SELECT matter_id, view_json FROM pipeline_step_seen WHERE step = 'fetch' AND matter_id IN ({marks})", tuple(chunk)).fetchall()
            for matter_id, view_json in rows:
                try:
                    status = json.loads(view_json).get("status")
                except (ValueError, AttributeError):
                    status = "todo"
                if status not in (NOT_NEEDED, "done"):
                    out.add(str(matter_id))
    return out


def raw_done_views(matter_id: str, *, db_path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    with ops_db.connect(db_path) as conn:
        rows = conn.execute("SELECT step, view_json, checked_utc FROM pipeline_step_done WHERE matter_id = ?", (str(matter_id),)).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for step, view_json, checked in rows:
        try:
            view = json.loads(view_json)
        except ValueError:
            continue
        if not whole_view(view, str(step)) or view.get("status") != "done":
            continue
        out[str(step)] = {**view, "checked_utc": checked}
    return out


def done_views(matter_id: str, *, db_path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    out = raw_done_views(matter_id, db_path=db_path)
    old = {k: out.pop(k) for k in LEGACY_FOLDER_STEPS if k in out}
    if old and folded_done({**out, **old}, "fetch" not in old and str(matter_id) in fetch_unfinished_matters([str(matter_id)], db_path=db_path)):
        marked = next((v["outside"] for v in old.values() if v.get("outside")), "")
        view = _outside_view(FOLDER_STEP, "Done outside Case flow (marked on the earlier steps).", [], marked) if marked else {
            "key": FOLDER_STEP,
            "number": STEP_NUMBERS.get(FOLDER_STEP),
            "label": next(label for k, label, _m in STEPS if k == FOLDER_STEP),
            "status": "done",
            "summary": "The folder, the referral's papers and the unpacked files were all in place (read on the earlier steps).",
            "detail": [],
            "can_run": False,
            "run_label": "Run",
            "variants": [],
        }
        out[FOLDER_STEP] = {**view, "checked_utc": max(str(v.get("checked_utc") or "") for v in old.values())}
    return out


def remember_done(matter_id: str, view: dict[str, Any], *, db_path: str | Path | None = None) -> None:
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO pipeline_step_done (matter_id, step, view_json, checked_utc) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(matter_id, step) DO UPDATE SET view_json = excluded.view_json, checked_utc = excluded.checked_utc",
            (str(matter_id), str(view["key"]), json.dumps(view), ops_db.utc_now_z()),
        )
        conn.commit()


def seen_views(matter_id: str, *, db_path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    with ops_db.connect(db_path) as conn:
        rows = conn.execute("SELECT step, view_json, checked_utc FROM pipeline_step_seen WHERE matter_id = ?", (str(matter_id),)).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for step, view_json, checked in rows:
        try:
            view = json.loads(view_json)
        except ValueError:
            continue
        if whole_view(view, str(step)):
            out[str(step)] = {**view, "checked_utc": checked}
    return out


def remember_seen(matter_id: str, view: dict[str, Any], *, db_path: str | Path | None = None) -> None:
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO pipeline_step_seen (matter_id, step, view_json, checked_utc) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(matter_id, step) DO UPDATE SET view_json = excluded.view_json, checked_utc = excluded.checked_utc",
            (str(matter_id), str(view["key"]), json.dumps(view), ops_db.utc_now_z()),
        )
        conn.commit()


def forget_done(matter_id: str, step: str | None = None, *, db_path: str | Path | None = None) -> None:
    with ops_db.connect(db_path) as conn:
        if step == FOLDER_STEP:
            marks = ", ".join("?" for _ in (FOLDER_STEP, *LEGACY_FOLDER_STEPS))
            for table in ("pipeline_step_done", "pipeline_step_seen"):
                conn.execute(f"DELETE FROM {table} WHERE matter_id = ? AND step IN ({marks})", (str(matter_id), FOLDER_STEP, *LEGACY_FOLDER_STEPS))
        elif step is None:
            conn.execute("DELETE FROM pipeline_step_done WHERE matter_id = ?", (str(matter_id),))
            conn.execute("DELETE FROM pipeline_step_seen WHERE matter_id = ?", (str(matter_id),))
        else:
            conn.execute("DELETE FROM pipeline_step_done WHERE matter_id = ? AND step = ?", (str(matter_id), str(step)))
            conn.execute("DELETE FROM pipeline_step_seen WHERE matter_id = ? AND step = ?", (str(matter_id), str(step)))
        conn.commit()


def back_on_board(matter_id: str, *, db_path: str | Path | None = None) -> None:
    with ops_db.connect(db_path) as conn:
        conn.execute("DELETE FROM pipeline_board_removed WHERE matter_id = ?", (str(matter_id),))
        conn.commit()
    from onboarding.pipeline import board_sink

    board_sink.clear(matter_id, db_path=db_path)


def _open_amend_round(matter_id: str, *, db_path: str | Path | None = None) -> int | None:
    from onboarding.pipeline import step_amend

    rows = step_amend.rounds(matter_id, db_path=db_path)
    current = step_amend.open_round(rows)
    return int(current["round"]) if current and current["status"] == step_amend.PREPARED else None


def _marked_outside(matter_id: str, step: str, *, db_path: str | Path | None = None) -> bool:
    return bool((done_views(matter_id, db_path=db_path).get(step) or {}).get("outside"))


def reset_step(matter_id: str, step: str, by: str, *, ctx: Context | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    _module(step)
    ctx, who = _open_matter(matter_id, by, ctx=ctx, db_path=db_path)
    if step == "amend" and not _marked_outside(ctx.matter_id, step, db_path=db_path):
        raise PipelineError(f"{step_ref('amend')} has no mark to forget: its rounds are approved or discarded")
    forget_done(ctx.matter_id, step, db_path=db_path)
    number = STEP_NUMBERS.get(step)
    log_event(ctx.matter_id, step, STEP_RESET, f"Step {number}'s mark forgotten by {who}. Nothing was deleted.", who, get_mode(db_path=db_path), db_path=db_path)
    forget_cached(ctx.matter_id)
    return pipeline(ctx.matter_id, ctx=_fresh(ctx), db_path=db_path)



BY_HAND, FOUND, FILED = "by_hand", "found", "filed"
SENT_SOURCE = "sent"
OUTSIDE_EVENT = "outside"
FOUND_BY = "Case flow"


def london_date(now: dt.datetime | None = None) -> str:
    from zoneinfo import ZoneInfo

    moment = (now or dt.datetime.now(dt.timezone.utc)).astimezone(ZoneInfo("Europe/London"))
    return f"{moment.day} {moment:%B %Y}"


def _outside_view(key: str, summary: str, detail: list[str], how: str) -> dict[str, Any]:
    labels = {k: label for k, label, _mod in STEPS}
    return {
        "key": key,
        "number": STEP_NUMBERS.get(key),
        "label": labels[key],
        "status": "done",
        "summary": summary,
        "detail": detail,
        "can_run": False,
        "run_label": "Run",
        "variants": [],
        "outside": how,
    }


def outside_done(matter_id: str, *, db_path: str | Path | None = None) -> set[str]:
    return {key for key, view in done_views(matter_id, db_path=db_path).items() if view.get("outside")}


def mark_done(
    matter_id: str, step: str, by: str, note: str = "", *, ctx: Context | None = None, db_path: str | Path | None = None, source: str = BY_HAND
) -> dict[str, Any]:
    who = str(by or "").strip()[:80]
    if not who:
        raise PipelineError("type your name first")
    mod = _module(step)
    ctx = ctx or load_context(matter_id)
    if ctx.closed:
        raise PipelineError("this matter is closed")
    locked, lock_reason = lock_state(ctx.matter_id, db_path=db_path)
    if locked:
        raise PipelineError(lock_reason)
    if step == "amend":
        waiting = _open_amend_round(ctx.matter_id, db_path=db_path)
        if waiting is not None:
            raise PipelineError(f"round {waiting} of {step_ref('amend')} is waiting: approve or discard it first")
    text = re.sub(r"\s+", " ", str(note or "")).strip()[:300]
    back_on_board(ctx.matter_id, db_path=db_path)
    summary = f"Done outside Case flow by {who} on {london_date()}." if source == BY_HAND else f"Sent to the client on {london_date()}."
    if step in REPEAT_STEPS:
        pending = list(mod.pending_instances(ctx, db_path=db_path))
        if not pending:
            raise PipelineError("nothing is waiting on this step to mark done")
        mode = get_mode(db_path=db_path)
        line = f"{summary} Note: {text}" if text else summary
        for instance in pending:
            log_event(ctx.matter_id, step, OUTSIDE_EVENT, line, who, mode, db_path=db_path, instance=instance)
        hook = getattr(mod, "on_marked_done", None)
        if hook:
            hook(ctx, pending, db_path=db_path)
        forget_cached(ctx.matter_id)
        return pipeline(ctx.matter_id, ctx=_fresh(ctx), db_path=db_path)
    if step in done_views(ctx.matter_id, db_path=db_path):
        raise PipelineError("this step is already done")
    remember_done(ctx.matter_id, _outside_view(step, summary, [f"Note: {text}"] if text else [], source), db_path=db_path)
    log_event(ctx.matter_id, step, OUTSIDE_EVENT, f"{summary} Note: {text}" if text else summary, who, get_mode(db_path=db_path), db_path=db_path)
    forget_cached(ctx.matter_id)
    imply_earlier_steps(ctx.matter_id, ctx, db_path=db_path)
    fresh = Context(**{f.name: getattr(ctx, f.name) for f in dataclasses.fields(ctx) if f.name != "_cache"})
    return pipeline(ctx.matter_id, ctx=fresh, db_path=db_path)


def _ancestors(key: str) -> set[str]:
    seen: set[str] = set()
    todo = list(AUTO_NEEDS.get(key, ()))
    while todo:
        need = todo.pop()
        if need not in seen:
            seen.add(need)
            todo.extend(AUTO_NEEDS.get(need, ()))
    return seen


def _by_a_person(by: Any) -> bool:
    return str(by or "").strip().lower() not in ("", "auto", FOUND_BY.lower())


def person_done_steps(matter_id: str, *, db_path: str | Path | None = None) -> set[str]:
    keys = {k for k, v in done_views(matter_id, db_path=db_path).items() if v.get("outside") == BY_HAND and k in AUTO_NEEDS}
    reset: set[str] = set()
    for e in active_events(matter_id, limit=1000, db_path=db_path):
        step = e.get("step")
        if e.get("status") == STEP_RESET:
            reset.add(step)
        elif e.get("status") == "ok" and step in AUTO_NEEDS and step not in reset and _by_a_person(e.get("by")):
            keys.add(step)
    return keys


def imply_earlier_steps(matter_id: str, ctx: Context | None = None, *, db_path: str | Path | None = None) -> list[str]:
    try:
        person = person_done_steps(matter_id, db_path=db_path)
        if not person:
            return []
        needed_by: dict[str, str] = {}
        for key in AUTO_ORDER:
            if key in person:
                for ancestor in _ancestors(key):
                    needed_by.setdefault(ancestor, key)
        settled = outside_done(matter_id, db_path=db_path)
        todo = [k for k in AUTO_ORDER if k in needed_by and k not in person and k not in settled and k not in REPEAT_STEPS]
        if not todo:
            return []
        ctx = ctx or load_context(matter_id)
        implied: list[str] = []
        for key in todo:
            if key == "amend" and _open_amend_round(ctx.matter_id, db_path=db_path) is not None:
                continue
            try:
                if (_module(key).status(ctx) or {}).get("status") == "done":
                    continue
            except Exception:
                pass
            summary = f"Taken as done: step {STEP_NUMBERS.get(needed_by[key])} was done by a person, and it needs this step."
            remember_done(ctx.matter_id, _outside_view(key, summary, [], FOUND), db_path=db_path)
            log_event(ctx.matter_id, key, OUTSIDE_EVENT, summary, FOUND_BY, get_mode(db_path=db_path), db_path=db_path)
            implied.append(key)
        if implied:
            forget_cached(ctx.matter_id)
        return implied
    except Exception:
        return []


def _fresh(ctx: Context) -> Context:
    return Context(**{f.name: getattr(ctx, f.name) for f in dataclasses.fields(ctx) if f.name != "_cache"})


def _open_matter(matter_id: str, by: str, *, ctx: Context | None, db_path: str | Path | None) -> tuple[Context, str]:
    who = str(by or "").strip()[:80]
    if not who:
        raise PipelineError("type your name first")
    ctx = ctx or load_context(matter_id)
    if ctx.closed:
        raise PipelineError("this matter is closed")
    locked, lock_reason = lock_state(ctx.matter_id, db_path=db_path)
    if locked:
        raise PipelineError(lock_reason)
    return ctx, who


def confirm_court(
    matter_id: str, by: str, court: str, email: str = "", *, ctx: Context | None = None, db_path: str | Path | None = None
) -> dict[str, Any]:
    from onboarding.pipeline import step_court_email

    ctx, who = _open_matter(matter_id, by, ctx=ctx, db_path=db_path)
    try:
        recorded = step_court_email.confirm(ctx, court, email)
    except ValueError as exc:
        raise PipelineError(str(exc)) from exc
    log_event(ctx.matter_id, "court_email", "info", f"Court confirmed by {who}: {recorded}", who, get_mode(db_path=db_path), db_path=db_path)
    forget_cached(ctx.matter_id)
    return pipeline(ctx.matter_id, ctx=_fresh(ctx), db_path=db_path)


def add_service_recipient(
    matter_id: str, by: str, kind: str, name: str, email: str, *, ctx: Context | None = None, db_path: str | Path | None = None
) -> dict[str, Any]:
    from onboarding.pipeline import step_serve_other

    ctx, who = _open_matter(matter_id, by, ctx=ctx, db_path=db_path)
    try:
        added = step_serve_other.add_recipient(ctx, kind, name, email, who, db_path=db_path)
    except ValueError as exc:
        raise PipelineError(str(exc)) from exc
    log_event(ctx.matter_id, "serve_other", "info", f"Recipient added by {who}: {added}", who, get_mode(db_path=db_path), db_path=db_path)
    forget_cached(ctx.matter_id)
    return pipeline(ctx.matter_id, ctx=_fresh(ctx), db_path=db_path)


def require_personal_service(
    matter_id: str, by: str, *, ctx: Context | None = None, db_path: str | Path | None = None
) -> dict[str, Any]:
    from onboarding.pipeline import step_serve

    ctx, who = _open_matter(matter_id, by, ctx=ctx, db_path=db_path)
    if not step_serve.required_mark(ctx, db_path=db_path):
        log_event(
            ctx.matter_id, "serve", "info", f"Personal service marked required by {who}.", who, get_mode(db_path=db_path),
            db_path=db_path, instance=step_serve.REQUIRED_INSTANCE,
        )
        forget_cached(ctx.matter_id)
    return pipeline(ctx.matter_id, ctx=_fresh(ctx), db_path=db_path)


FILED_STEPS: dict[str, tuple[str, str]] = {
    "loa": ("email", "Letter of Authority"),
    "ws": ("statement", "witness statement"),
}


def record_filed(matter_id: str, kind: str, where: str = "", *, db_path: str | Path | None = None) -> bool:
    mid = str(matter_id or "").strip()
    if not mid or kind not in FILED_STEPS:
        return False
    step, what = FILED_STEPS[kind]
    if step in outside_done(mid, db_path=db_path):
        return False
    summary = f"The signed {what} came back and was filed on {london_date()}."
    detail = [f"Filed: {where}."] if str(where or "").strip() else []
    remember_done(mid, _outside_view(step, summary, detail, FILED), db_path=db_path)
    log_event(mid, step, OUTSIDE_EVENT, " ".join([summary, *detail]), FOUND_BY, get_mode(db_path=db_path), db_path=db_path)
    forget_cached(mid)
    return True


def record_scanned_order(
    matter_id: str,
    path: str,
    by: str,
    *,
    confirm: bool = False,
    mode: str = "manual",
    ctx: Context | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    from onboarding.pipeline import step_court_reply

    ctx, who = _open_matter(matter_id, by, ctx=ctx, db_path=db_path)
    out = step_court_reply.record_scanned(ctx, path, who, confirm=confirm, mode=mode, db_path=db_path)
    if out["ok"]:
        back_on_board(ctx.matter_id, db_path=db_path)
        forget_cached(ctx.matter_id)
    return {"ok": bool(out["ok"]), "message": out["summary"], "needs_confirm": bool(out.get("needs_confirm"))}


def active_events(matter_id: str, *, limit: int = 200, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    out = []
    for e in events(matter_id, limit=limit, db_path=db_path):
        if e["step"] == "reset":
            break
        out.append(e)
    return out


def last_ok_event(
    matter_id: str, step: str, *, db_path: str | Path | None = None, instance: str | None = None
) -> dict[str, Any] | None:
    if instance is not None:
        with ops_db.connect(db_path) as conn:
            return ops_db.last_ok_pipeline_event(conn, str(matter_id), step, instance=instance)
    for e in active_events(matter_id, db_path=db_path):
        if e["step"] == step and e["status"] == STEP_RESET:
            return None
        if e["step"] == step and e["status"] == "ok":
            return e
    return None


def events(matter_id: str, *, limit: int = 60, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT event_id, step, status, summary, by_name, mode, created_utc, instance, links, actor_kind FROM pipeline_events "
            "WHERE matter_id = ? ORDER BY created_utc DESC, rowid DESC LIMIT ?",
            (str(matter_id), int(limit)),
        ).fetchall()
    keys = ("event_id", "step", "status", "summary", "by", "mode", "created_utc", "instance", "links", "actor_kind")
    return [
        {**dict(zip(keys, r)), "step": canonical_step(str(r[1])), "links": _links(r[8]), "actor_kind": actor_kind.for_stored(r[9], r[4])}
        for r in rows
    ]


def _links(raw: Any) -> list[dict[str, str]]:
    try:
        rows = json.loads(raw) if isinstance(raw, str) else list(raw or [])
    except ValueError:
        return []
    return [
        {"label": str(r.get("label") or "Open"), "url": str(r.get("url"))}
        for r in rows
        if isinstance(r, dict) and str(r.get("url") or "").startswith("https://")
    ]




def _module(key: str):
    for k, _label, mod in STEPS:
        if k == key:
            return importlib.import_module(mod)
    raise PipelineError(f"unknown step: {key}")


def _step_view(ctx: Context, key: str, label: str, module: str) -> dict[str, Any]:
    mod = importlib.import_module(module)
    try:
        if key == "court_pack":
            mod.auto_finish(ctx)
        if key == "ws_sign":
            importlib.import_module("onboarding.pipeline.statement_draft_cleanup").auto_clean(ctx)
        state = mod.status(ctx)
    except Exception as exc:
        state = result("unknown", "Could not read this step just now.", [type(exc).__name__])
    if not isinstance(state, dict) or state.get("status") not in STATUSES or not str(state.get("summary") or "").strip():
        said = state.get("status") if isinstance(state, dict) else type(state).__name__
        state = result("unknown", "This step gave no answer just now. Open Case flow again, or mark the step done if it is.", [f"Step answer: {said or 'nothing'}"])
    state.setdefault("can_run", False)
    state.setdefault("run_label", "Run")
    state.setdefault("variants", [])
    state["detail"] = [str(line) for line in (state.get("detail") or []) if str(line or "").strip()]
    state["links"] = _links(list(state.get("links") or []) + _shown_links(ctx, key))
    return {**state, "key": key, "number": STEP_NUMBERS.get(key), "label": label}


def _shown_links(ctx: Context, key: str) -> list[dict[str, str]]:
    try:
        from onboarding.pipeline import court_common

        return court_common.step_links(ctx, key)
    except Exception:
        return []


def default_actor(view: dict[str, Any]) -> str:
    status = view.get("status")
    if status in ("done", NOT_NEEDED):
        return ""
    if status == "attention":
        return ACTOR_YOU
    return ACTOR_FLOW


def with_actor(view: dict[str, Any], mode: str) -> dict[str, Any]:
    actor = view.get("actor")
    actor = actor if actor in ACTORS else default_actor(view)
    if mode != "auto" and actor == ACTOR_FLOW and view.get("status") == "todo" and view.get("can_run"):
        actor = ACTOR_YOU
    return {**view, "actor": actor}


PIPELINE_TTL_SECONDS = 8.0
POLL_TTL_SECONDS = 60.0
AUTO_SEEN_MAX_AGE_SECONDS = 2700.0
_REVALIDATING: dict[str, Any] = {}
_PIPELINE_CACHE: dict[str, tuple[float, dict[str, Any], tuple]] = {}


def _signature(matter_id: str, *, db_path: str | Path | None = None) -> tuple:
    mid = str(matter_id)
    with ops_db.connect(db_path) as conn:
        log = conn.execute("SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM pipeline_events WHERE matter_id = ?", (mid,)).fetchone()
        triggers = tuple((t["trigger_id"], t["consumed_utc"]) for t in ops_db.pipeline_triggers(conn, mid, include_consumed=True))
    own = matter_setting(mid, db_path=db_path)["setting"]
    return (tuple(log), triggers, get_mode(db_path=db_path), own)


def forget_cached(matter_id: str | None = None) -> None:
    if matter_id is None:
        _PIPELINE_CACHE.clear()
    else:
        _PIPELINE_CACHE.pop(str(matter_id), None)


def auto_stalled_reason(log: list[dict[str, Any]]) -> str:
    for event in log:
        if event.get("status") == "ok":
            return ""
        if event.get("status") in (WAITING, HELD) and str(event.get("summary") or "").strip():
            text = str(event["summary"]).strip()
            for prefix in (SKIPPED_PREFIX, WAITING_PREFIX):
                if text.startswith(prefix):
                    text = text[len(prefix):]
                    break
            return text[:300]
    return ""


def lock_state(matter_id: str, *, db_path: str | Path | None = None) -> tuple[bool, str]:
    return False, ""


def pipeline(
    matter_id: str,
    *,
    ctx: Context | None = None,
    db_path: str | Path | None = None,
    fresh: bool = False,
    poll: bool = False,
    stale_ok: bool = False,
    reread: bool = False,
) -> dict[str, Any]:
    import time
    from concurrent.futures import ThreadPoolExecutor

    key = str(matter_id)
    hit = _PIPELINE_CACHE.get(key)
    reusable = not fresh and ctx is None and db_path is None
    if hit and reusable and not reread:
        age = time.monotonic() - hit[0]
        if age < PIPELINE_TTL_SECONDS:
            return hit[1]
        if poll and age < POLL_TTL_SECONDS and hit[2] == _signature(key):
            return hit[1]
    signature = _signature(key) if reusable else ()
    ctx = ctx or load_context(matter_id)
    saved = {
        k: v
        for k, v in done_views(ctx.matter_id, db_path=db_path).items()
        if (not fresh or v.get("outside")) and k not in REPEAT_STEPS
    }
    seen: dict[str, dict[str, Any]] = {}
    revalidate = False
    if stale_ok and not fresh:
        manual = get_mode(db_path=db_path) == "manual"
        earlier = {k: v for k, v in seen_views(ctx.matter_id, db_path=db_path).items() if k not in saved}
        if manual:
            seen = {k: v for k, v in earlier.items() if k not in REPEAT_STEPS}
        else:
            seen = {k: v for k, v in earlier.items() if _seen_age_seconds(v) < AUTO_SEEN_MAX_AGE_SECONDS}
            revalidate = bool(seen)
    live =[step for step in STEPS if step[0] not in saved and step[0] not in seen]
    with ThreadPoolExecutor(max_workers=max(1, len(live))) as pool:
        checked = dict(zip((step[0] for step in live), pool.map(lambda step: _step_view(ctx, *step), live)))
    for step_key, view in checked.items():
        if step_key in REPEAT_STEPS and view.get("status") == "done":
            if whole_view(view, step_key):
                remember_seen(ctx.matter_id, view, db_path=db_path)
            continue
        if view.get("status") == "done":
            remember_done(ctx.matter_id, view, db_path=db_path)
        elif whole_view(view, step_key):
            remember_seen(ctx.matter_id, view, db_path=db_path)
    views = [{**(saved.get(step[0]) or seen.get(step[0]) or checked[step[0]]), "number": STEP_NUMBERS.get(step[0]), "label": step[1]} for step in STEPS]
    mode = get_mode(db_path=db_path)
    own = matter_setting(ctx.matter_id, db_path=db_path)
    effective = effective_mode(ctx.matter_id, db_path=db_path, own=own["setting"])
    log = events(ctx.matter_id, db_path=db_path)
    views = [_with_folder_stop(view, log) for view in views]
    views = [{**with_actor(view, effective), "resettable": view.get("status") == "done" and view["key"] not in REPEAT_STEPS and (view["key"] != "amend" or bool(view.get("outside")))} for view in views]
    if effective == "auto":
        views = [_with_auto_note(view, log) for view in views]
    auto_reason = auto_stalled_reason(log) if effective == "auto" else ""
    locked, lock_reason = lock_state(ctx.matter_id, db_path=db_path)
    out = {
        "matter_id": ctx.matter_id,
        "client_name": ctx.client_name,
        "mode": mode,
        "mode_by": mode_stamp(db_path=db_path)["by"],
        "mode_at": mode_stamp(db_path=db_path)["at"],
        "matter_mode": own["setting"],
        "matter_mode_by": own["by"],
        "matter_mode_at": own["at"],
        "effective_mode": effective,
        "auto_reason": auto_reason,
        "locked": locked,
        "lock_reason": lock_reason,
        "steps": views,
        "events": log,
    }
    from onboarding.pipeline import waiting

    pit_stop = "" if ctx.closed else waiting.derive({v["key"]: v for v in views}, email_sent=waiting.sent_check(ctx.matter_id, ctx))
    out["waiting"] = {"state": pit_stop, "label": waiting.label(pit_stop)}
    if db_path is None:
        waiting.refresh(ctx.matter_id, pit_stop)
        _PIPELINE_CACHE[key] = (time.monotonic(), out, signature)
        if revalidate:
            _reread_in_background(key)
    return out


def open_seen_age(matter_id: str, *, db_path: str | Path | None = None) -> float:
    saved = {k for k in done_views(matter_id, db_path=db_path) if k not in REPEAT_STEPS}
    seen = seen_views(matter_id, db_path=db_path)
    ages = [_seen_age_seconds(seen[key]) if key in seen else float("inf") for key, *_rest in STEPS if key not in saved]
    return max(ages, default=0.0)


def _seen_age_seconds(view: dict[str, Any]) -> float:
    try:
        read = dt.datetime.fromisoformat(str(view.get("checked_utc") or "").replace("Z", "+00:00"))
    except ValueError:
        return float("inf")
    if read.tzinfo is None:
        read = read.replace(tzinfo=dt.timezone.utc)
    return (dt.datetime.now(dt.timezone.utc) - read).total_seconds()


def _reread_in_background(matter_id: str) -> None:
    if matter_id in _REVALIDATING:
        return

    def work() -> None:
        try:
            pipeline(matter_id, reread=True)
        except Exception:
            pass
        finally:
            _REVALIDATING.pop(matter_id, None)

    thread = threading.Thread(target=work, name=f"pipeline-reread-{matter_id}", daemon=True)
    _REVALIDATING[matter_id] = thread
    thread.start()


def activity(matter_id: str, *, limit: int = 60, db_path: str | Path | None = None) -> dict[str, Any]:
    mid = str(matter_id or "").strip()
    if not mid.isdigit():
        raise PipelineError("matter_id must be a matter number")
    shown = [e for e in events(mid, limit=limit * 2, db_path=db_path) if e["status"] != STARTED]
    return {"matter_id": mid, "events": shown[:limit]}


def _with_folder_stop(view: dict[str, Any], log: list[dict[str, Any]]) -> dict[str, Any]:
    for e in log:
        if e["step"] == "reset":
            break
        if e["step"] == view["key"] and e["status"] != folder_guard.INFO:
            if e["status"] == "failed" and str(e["summary"]).startswith(folder_guard.EVENT_PREFIX) and view.get("status") != "done":
                return {**view, "status": "attention", "summary": e["summary"], "actor": ACTOR_YOU}
            break
    return view


def _with_auto_note(view: dict[str, Any], log: list[dict[str, Any]]) -> dict[str, Any]:
    for e in log:
        if e["step"] == "reset":
            break
        if e["step"] == view["key"]:
            if e["status"] in (WAITING, HELD):
                return {**view, "detail": [*view.get("detail", []), f"Auto: {e['summary']}"]}
            if e["status"] == "failed" and e.get("mode") == "auto":
                since_reset = list(itertools.takewhile(lambda x: x["step"] != "reset", log))
                tries = failed_attempts(view["key"], since_reset)
                due = None if tries >= AUTO_ATTEMPTS or retry_policy.CASEFLOW_AUTO.is_permanent(str(e["summary"])) else retry_policy.CASEFLOW_AUTO.next_try(str(e.get("created_utc") or ""), tries)
                return {
                    **view, "auto_tries": tries, "auto_max": AUTO_ATTEMPTS,
                    **({"auto_next": due.astimezone(ZoneInfo("Europe/London")).strftime("%H:%M")} if due else {}),
                    "detail": [*view.get("detail", []), f"Auto: try {tries} of {AUTO_ATTEMPTS} failed. {e['summary']}"],
                }
            break
    return view


@contextlib.contextmanager
def step_claim(matter_id: str, step: str, by: str, *, db_path: str | Path | None = None):
    with ops_db.connect(db_path) as conn:
        token = ops_db.claim_pipeline_step(conn, str(matter_id), step, by)
    if not token:
        raise PipelineError("this step is already running for this matter; wait for it to finish")
    try:
        yield
    finally:
        with ops_db.connect(db_path) as conn:
            ops_db.release_pipeline_step(conn, str(matter_id), step, token)


def run_step(
    matter_id: str,
    step: str,
    by: str,
    *,
    variant: str = "",
    mode: str = "manual",
    ctx: Context | None = None,
    db_path: str | Path | None = None,
    on_request: bool = False,
) -> dict[str, Any]:
    if not str(by or "").strip():
        raise PipelineError("type your name first")
    mod = _module(step)
    ctx = ctx or load_context(matter_id)
    if not on_request:
        if ctx.closed:
            raise PipelineError("this matter is closed")
        locked, lock_reason = lock_state(ctx.matter_id, db_path=db_path)
        if locked:
            raise PipelineError(lock_reason)
    with step_claim(ctx.matter_id, step, by, db_path=db_path):
        return _run_claimed_step(mod, ctx, matter_id, step, by, variant=variant, mode=mode, db_path=db_path, on_request=on_request)


def _run_claimed_step(
    mod: Any, ctx: Context, matter_id: str, step: str, by: str, *, variant: str, mode: str, db_path: str | Path | None, on_request: bool
) -> dict[str, Any]:
    forget_done(ctx.matter_id, step, db_path=db_path)
    if mode == "manual" and not on_request:
        back_on_board(ctx.matter_id, db_path=db_path)
    log_event(ctx.matter_id, step, STARTED, "Started.", by, mode, db_path=db_path)
    instance = ""
    links: list[dict[str, str]] = []
    not_known = False
    ctx._cache.pop(RUN_LINKS, None)
    try:
        runner = getattr(mod, "run_on_request", mod.run) if on_request else mod.run
        with folder_guard.guarded(ctx, step, by=by, mode=mode, db_path=db_path, allow_create=step in ("record", FOLDER_STEP)):
            out = runner(ctx, variant=variant, by=by)
        ok = bool(out.get("ok", True))
        message = str(out.get("summary") or ("Done." if ok else "Did not finish."))
        instance = str(out.get("instance") or "")
        links = _links(list(out.get("links") or []) + list(ctx._cache.get(RUN_LINKS) or []))
    except folder_guard.FolderStop as stop:
        ok, message = False, f"{stop} {folder_guard.KEPT_NOTE}"
        not_known = stop.kind == folder_guard.UNKNOWN
    except PipelineError:
        raise
    except Exception as exc:
        ok, message = False, f"Stopped: {_plain(exc)}"
    if ok:
        from onboarding.pipeline import accreditation

        billed = accreditation.bill_letter(
            ctx.matter_id,
            step,
            {"status": "ok", "summary": message, "instance": instance},
            client_name=ctx.client_name,
            document_url=links[0]["url"] if links else "",
            db_path=db_path,
        )
        message = (message[: 300 - len(billed)] + billed) if billed else message
    log_event(ctx.matter_id, step, "ok" if ok else (WAITING if not_known else "failed"), message, by, mode, db_path=db_path, instance=instance, links=links)
    if not ok and not not_known and mode == "auto":
        from onboarding.pipeline import blockers

        blockers.record(ctx.matter_id, step, blockers.AUTO_FAILED, message, by, db_path=db_path)
    forget_cached(ctx.matter_id)
    if ok and not on_request and _by_a_person(by):
        imply_earlier_steps(ctx.matter_id, ctx, db_path=db_path)
    if on_request:
        return {"ok": ok, "message": message, "links": links}
    fresh = Context(**{f.name: getattr(ctx, f.name) for f in dataclasses.fields(ctx) if f.name != "_cache"})
    return {"ok": ok, "message": message, "links": links, "pipeline": pipeline(ctx.matter_id, ctx=fresh, db_path=db_path)}


def _plain(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return re.sub(r"\s+", " ", text)[:200]


RUN, DONE, STOP = "run", "done", "stop"
LATER = "later"


def auto_variant(mod, variants: list[dict[str, str]]) -> tuple[str, str]:
    keys = [str(v.get("key") or "") for v in variants]
    if not keys:
        return "", ""
    defaults = [str(getattr(mod, "AUTO_VARIANT", "") or ""), *(str(d) for d in getattr(mod, "AUTO_VARIANTS", ()) or ())]
    default = next((d for d in defaults if d and d in keys), "")
    if default:
        return default, ""
    if len(keys) == 1:
        return "", f'only a person can choose "{variants[0].get("label") or keys[0]}".'
    return "", f"choose between {len(keys)} options."


AUTO_ATTEMPTS = retry_policy.CASEFLOW_AUTO.max_attempts
READ_ONLY_STEPS = ("record",)
GAVE_UP_PREFIX = "Waiting for a person: auto mode tried"
BLOCKED_NOTICE_KIND = "caseflow_step_blocked"


def failed_attempts(key: str, active: list[dict[str, Any]], side: tuple[str, ...] = ()) -> int:
    count = 0
    for e in active:
        if e["step"] != key or e["status"] not in ("ok", "failed") or e.get("instance") in side:
            continue
        if e["status"] == "ok":
            break
        if e.get("mode") != "auto":
            return 0
        count += 1
    return count


def warn_still_failing(ctx: "Context", key: str, why: str, *, db_path: str | Path | None = None) -> None:
    try:
        troubleshooter.raise_block(ctx.matter_id, ctx.client_name, key, troubleshooter.STILL_FAILING, why, db_path=db_path)
    except Exception:
        pass


def give_up(ctx: "Context", key: str, why: str, *, db_path: str | Path | None = None) -> None:
    label = key.replace("_", " ")
    try:
        if not troubleshooter.raise_block(ctx.matter_id, ctx.client_name, key, troubleshooter.GAVE_UP, why, db_path=db_path):
            return
    except Exception:
        pass
    try:
        from onboarding.pipeline import court_common as cc

        cc.alert(f"Case flow: auto mode could not do the {label} step for matter {ctx.matter_id} after {AUTO_ATTEMPTS} tries. Do it by hand or fix the block.", ctx.matter_id)
    except Exception:
        pass


def auto_decision(
    key: str, mod, state: dict[str, Any], active: list[dict[str, Any]], ever: list[dict[str, Any]]
) -> tuple[str, str]:
    status = state.get("status")
    if status == NOT_NEEDED:
        return DONE, ""
    if key in REPEAT_STEPS and state.get("idle"):
        return DONE, ""
    side = tuple(getattr(mod, "SIDE_INSTANCES", ()) or ())
    last = next((e for e in active if e["step"] == key and e["status"] in ("ok", "failed") and e.get("instance") not in side), None)
    checked = key != "record" or bool(last and last["status"] == "ok")
    if status == "done" and checked:
        return DONE, ""
    if key in DRAFT_STEPS and key not in REPEAT_STEPS and any(e["step"] == key and e["status"] == "ok" for e in ever):
        return STOP, WAITING_PREFIX + "this was made once already; a person decides whether to make another."
    if last and last["status"] == "failed":
        tries = failed_attempts(key, active, side)
        if tries >= AUTO_ATTEMPTS:
            return STOP, f"{GAVE_UP_PREFIX} {tries} times and it failed each time ({str(last.get('summary') or 'no reason given')[:140]}). Do it by hand, or fix what blocked it."
        if tries > 0 and retry_policy.CASEFLOW_AUTO.is_permanent(str(last.get("summary") or "")):
            return STOP, f"{GAVE_UP_PREFIX} {tries} time{'s' if tries != 1 else ''} and trying again cannot fix it ({str(last.get('summary') or '')[:140]}). Do it by hand, or fix what blocked it."
        retry = tries > 0 and status == "attention" and bool(state.get("can_run")) and not str(last.get("summary") or "").startswith(folder_guard.EVENT_PREFIX)
        if not retry and (tries == 0 or status in ("done", "attention") or not state.get("can_run")):
            return STOP, WAITING_PREFIX + f"the last run stopped ({str(last.get('summary') or 'no reason given')[:160]})"
    else:
        retry = False
    if checked and status == "attention" and not retry:
        return STOP, WAITING_PREFIX + str(state.get("summary") or "this step needs a person to look at it.")
    runnable = status == "todo" or retry or (key == "record" and not checked)
    if not runnable or not state.get("can_run"):
        return STOP, "Waiting: " + str(state.get("summary") or "this step cannot run yet.")
    variant, why = auto_variant(mod, list(state.get("variants") or []))
    if why:
        return STOP, WAITING_PREFIX + why
    if last and last["status"] == "failed":
        tries = failed_attempts(key, active, side)
        later = retry_policy.CASEFLOW_AUTO.wait_left(str(last.get("created_utc") or ""), tries) if tries else None
        if later is not None:
            return LATER, later.astimezone(ZoneInfo("Europe/London")).strftime("%H:%M")
    return RUN, variant


def _note(matter_id: str, step: str, status: str, summary: str, *, db_path: str | Path | None = None) -> None:
    newest = next((e for e in active_events(matter_id, db_path=db_path) if e["step"] == step), None)
    if newest and newest["status"] == status and newest["summary"] == summary[:300]:
        return
    log_event(matter_id, step, status, summary, "auto", "auto", db_path=db_path)
    forget_cached(matter_id)


@contextlib.contextmanager
def _auto_lock(matter_id: str, db_path: str | Path | None = None):
    import fcntl

    mid = str(matter_id)
    name = f".pipeline-auto-{mid if mid.isdigit() else 'invalid'}.lock"
    with open(ops_db.resolve_ops_db_path(db_path).parent / name, "a+", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def auto_pass(matter_id: str, *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    if effective_mode(matter_id, db_path=db_path) != "auto":
        return []
    with _auto_lock(matter_id, db_path) as mine:
        if not mine:
            return []
        return _auto_steps(str(matter_id), db_path=db_path)


def sync_blocker(matter_id: str, *, db_path: str | Path | None = None) -> str:
    from onboarding.pipeline import sync_scan

    row = sync_scan.saved([matter_id], db_path=db_path).get(str(matter_id))
    if not row:
        return "no sync scan saved"
    if row["level"] < sync_scan.BARS:
        return f"sync level {row['level']} of {sync_scan.BARS}"
    if row["stale"]:
        return f"the last sync scan is over {sync_scan.STALE_DAYS} days old"
    if row["attention"]:
        return "the sync scan flags something to look at"
    if row["regressed"]:
        return "the sync scan shows it has lost sync"
    return ""


def _auto_steps(matter_id: str, *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    from agents import auto_draft_hold, email_filing_hold

    ctx = load_context(matter_id)
    if ctx.closed:
        _note(matter_id, AUTO_STEPS[0], WAITING, SKIPPED_PREFIX + "the matter is closed", db_path=db_path)
        return []
    if lock_state(ctx.matter_id, db_path=db_path)[0]:
        _note(matter_id, AUTO_STEPS[0], WAITING, SKIPPED_PREFIX + "the matter is locked", db_path=db_path)
        return []
    chosen = matter_setting(ctx.matter_id, db_path=db_path)["setting"] == "auto"
    if not chosen and not opened_after_auto_on(ctx, db_path=db_path):
        reason = OPENED_BEFORE_AUTO if auto_switched_on(db_path=db_path) else NO_AUTO_SINCE
        _note(matter_id, AUTO_STEPS[0], WAITING, WAITING_PREFIX + reason, db_path=db_path)
        return []
    if chosen and not opened_after_auto_on(ctx, db_path=db_path):
        why = sync_blocker(ctx.matter_id, db_path=db_path)
        if why:
            _note(matter_id, AUTO_STEPS[0], WAITING, WAITING_PREFIX + NOT_IN_SYNC.format(why=why), db_path=db_path)
            return []
    why = _follow_folder(ctx, FOLDER_STEP, db_path=db_path)
    if why:
        _note(matter_id, FOLDER_STEP, WAITING, (WAITING_PREFIX + why)[:300], db_path=db_path)
        return []
    imply_earlier_steps(matter_id, ctx, db_path=db_path)
    ran, _stuck = _auto_chain(matter_id, ctx, db_path=db_path)
    return ran


def _follow_folder(ctx: Context, step: str, *, db_path: str | Path | None = None) -> str:
    try:
        folder_guard.Guard(ctx, step, by="auto", mode="auto", db_path=db_path, allow_create=True).begin()
    except folder_guard.FolderStop as stop:
        return str(stop)
    return ""


def _auto_chain(matter_id: str, ctx: Context, *, db_path: str | Path | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    from agents import auto_draft_hold, email_filing_hold

    ran: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    passed: set[str] = set()
    stuck: list[str] = []

    def stop(key: str, status: str, note: str) -> None:
        _note(matter_id, key, status, note, db_path=db_path)
        stuck.append(key)
        if status == WAITING:
            troubleshooter.watch(ctx, key, note, events=active_events(matter_id, db_path=db_path), db_path=db_path)

    def passes(key: str) -> None:
        passed.add(key)
        troubleshooter.clear(matter_id, key, db_path=db_path)

    for key in AUTO_ORDER:
        if key in outside_done(matter_id, db_path=db_path):
            passes(key)
            continue
        if not all(n in passed for n in AUTO_NEEDS[key]):
            continue
        mod = _module(key)

        def decide():
            active = active_events(matter_id, db_path=db_path)
            seen[key] = mod.status(ctx)
            return auto_decision(key, mod, seen[key], active, events(matter_id, limit=1000, db_path=db_path))

        action, value = decide()
        if action == DONE:
            passes(key)
            continue
        if action == LATER:
            stuck.append(key)
            continue
        if action == STOP:
            stop(key, WAITING, value)
            if value.startswith(GAVE_UP_PREFIX):
                give_up(ctx, key, value, db_path=db_path)
            continue
        if key in DRAFT_STEPS and auto_draft_hold.is_held()[0]:
            stop(key, HELD, HELD_SUMMARY)
            continue
        if key in email_filing_hold.CASEFLOW_FILING_STEPS and email_filing_hold.is_held()[0]:
            stop(key, HELD, email_filing_hold.HELD_SUMMARY)
            continue
        blocker = getattr(mod, "auto_blocker", None)
        try:
            why = blocker(ctx) if blocker else ""
        except Exception as exc:
            why = f"the check before this step could not be made ({type(exc).__name__})."
        if not isinstance(why, str):
            why = "the check before this step gave no plain answer."
        if why:
            stop(key, WAITING, WAITING_PREFIX + why)
            continue
        out = run_step(matter_id, key, "auto", variant=value, mode="auto", db_path=db_path)
        ran.append({"step": key, "ok": out["ok"], "message": out["message"]})
        if not out["ok"]:
            stuck.append(key)
            tries_now = failed_attempts(key, active_events(matter_id, db_path=db_path))
            if tries_now >= AUTO_ATTEMPTS or retry_policy.CASEFLOW_AUTO.is_permanent(str(out["message"])):
                give_up(ctx, key, out["message"], db_path=db_path)
            elif retry_policy.CASEFLOW_AUTO.should_notify(tries_now):
                warn_still_failing(ctx, key, out["message"], db_path=db_path)
            if key in INDEPENDENT_STEPS:
                continue
            return ran, stuck
        ctx = load_context(matter_id)
        why = _follow_folder(ctx, key, db_path=db_path)
        if why:
            stop(key, WAITING, (WAITING_PREFIX + why)[:300])
            return ran, stuck
        action, value = decide()
        if action != DONE:
            stop(key, WAITING, value if action == STOP else "Waiting: the run finished but the step does not read as done yet.")
            continue
        passes(key)
    return ran, stuck


WORKER_BOOKS = dict(firm_profile.load_profile().worker_books)
SHARED_BOOKS = tuple(firm_profile.load_profile().shared_books)
AUTO_BOOKS = tuple(WORKER_BOOKS[worker] for worker in firm_profile.load_profile().auto_books)
AUTO_WINDOW_DAYS = 14


def live_path(path: str) -> str:
    cleaned = ops_db.normalise_graph_path(path)
    at = cleaned.lower().find(LIVE_BASE.lower() + "/")
    return f"{LIVE_BASE}/{cleaned[at + len(LIVE_BASE) + 1:]}" if at >= 0 else ""


def live_relative(path: str) -> str:
    return live_path(path)[len(LIVE_BASE) + 1 :].lower()


def caseflow_book(path: str) -> str:
    parts = live_relative(path).split("/")
    if len(parts) != 2 or not parts[1]:
        return ""
    return next((book for book in AUTO_BOOKS if book.lower() == parts[0]), "")


def recent_matters_in_books(books: tuple[str, ...] | None = None, *, days: int = AUTO_WINDOW_DAYS, limit: int | None = None) -> list[str]:
    import clientdb_sql

    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat().replace("+00:00", "Z")
    prefixes = [f"{LIVE_BASE}/{book}/%" for book in books] if books else [f"{LIVE_BASE}/%"]
    found: list[str] = []
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        for prefix in prefixes:
            cur.execute(
                "SELECT matter_id FROM dbo.matters WHERE closed_at IS NULL AND created_utc >= ? AND live_matter_folder LIKE ? ORDER BY matter_id DESC",
                (since, prefix),
            )
            found += [str(r[0]) for r in cur.fetchall()]
    return found if limit is None else found[:limit]


def auto_scan(*, db_path: str | Path | None = None) -> dict[str, Any]:
    mode = get_mode(db_path=db_path)
    try:
        own = matters_set_to(db_path=db_path)
    except Exception:
        return {"mode": mode, "matters": 0, "steps_run": 0}
    matters = sorted((mid for mid, setting in own.items() if setting == "auto"), key=lambda m: (len(m), m), reverse=True)
    if mode == "auto":
        recent = [mid for mid in recent_matters_in_books(limit=None) if mid not in own]
        matters += recent
    ran = 0
    for mid in matters:
        try:
            ran += len(auto_pass(mid, db_path=db_path))
        except Exception as exc:
            log_event(mid, "scan", "failed", f"Scan stopped: {_plain(exc)}", "auto", "auto", db_path=db_path)
    troubleshooter.backlog(db_path=db_path)
    return {"mode": mode, "matters": len(matters), "steps_run": ran}


_RUNNING: set[str] = set()


def start_auto_pass(matter_id: str) -> bool:
    import threading

    mid = str(matter_id)
    if mid in _RUNNING:
        return False
    _RUNNING.add(mid)

    def work() -> None:
        try:
            auto_pass(mid)
        except Exception as exc:
            log_event(mid, "auto", "failed", f"Auto run stopped: {_plain(exc)}", "auto", "auto")
        finally:
            _RUNNING.discard(mid)

    threading.Thread(target=work, daemon=True, name=f"pipeline-auto-{mid}").start()
    return True


from onboarding.pipeline import folder_guard, troubleshooter
