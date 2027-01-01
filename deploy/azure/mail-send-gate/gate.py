
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import html
import json
import os
import re
import urllib.parse
from pathlib import Path
from typing import Any, Iterable, Mapping

POLICY_PATH = Path(__file__).with_name("policy.json")
AI_DRAFTED = "AI DRAFTED"
COUNTDOWN_MINUTES = 15
MAX_SKEW_SECONDS = 300

LEAVING_SOON = "LEAVING SOON"
AUTO_SENT = "AUTO-SENT"
SEND_STOPPED = "SEND STOPPED"
LATE_GRACE_SECONDS = 600


def carries(draft: dict[str, Any], name: str) -> bool:
    return name.lower() in {str(c).strip().lower() for c in draft.get("categories") or []}


def load_policy(path: Path | str = POLICY_PATH) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _addresses(recipients: Iterable[dict[str, Any]] | None) -> list[str]:
    out = []
    for item in recipients or []:
        address = str(((item or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
        if address:
            out.append(address)
    return sorted(out)


_LINK = re.compile(r"""(?:https?:[/\\]*|(?<=["'=(\s])[/\\]{2}(?=[A-Za-z0-9]))[^\s"'<>()]*""", re.IGNORECASE)
_SCHEME_AND_SLASHES = re.compile(r"^(?:(https?):)?[/]*", re.IGNORECASE)
_REFUSED_HOST = "(refused)"


def link_hosts_in(body: str) -> list[str]:
    hosts = []
    text = re.sub(r"[\t\n\r]", "", html.unescape(body))
    for raw in _LINK.findall(text):
        url = _SCHEME_AND_SLASHES.sub(lambda m: (m.group(1) or "https").lower() + "://", raw.replace("\\", "/"), count=1)
        try:
            parts = urllib.parse.urlsplit(url)
            host = (parts.hostname or "").rstrip(".").lower()
        except ValueError:
            host = ""
        hosts.append(_REFUSED_HOST if not host or "@" in parts.netloc else host)
    return hosts


def _body_text(draft: dict[str, Any]) -> str:
    return str(((draft.get("body") or {}).get("content")) or "").replace("\r\n", "\n").strip()


def content_hash(draft: dict[str, Any], attachments: Iterable[dict[str, Any]], key: bytes) -> str:
    parts = []
    for att in attachments or []:
        raw = str(att.get("contentBytes") or "")
        parts.append([str(att.get("name") or ""), int(att.get("size") or 0), hashlib.sha256(raw.encode()).hexdigest()])
    canonical = {
        "subject": str(draft.get("subject") or "").strip(),
        "body": _body_text(draft),
        "to": _addresses(draft.get("toRecipients")),
        "cc": _addresses(draft.get("ccRecipients")),
        "bcc": _addresses(draft.get("bccRecipients")),
        "attachments": sorted(parts),
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hmac.new(key, blob, hashlib.sha256).hexdigest()


def _listed(rule: dict[str, Any], key: str, env: Mapping[str, str]) -> tuple[list[str], bool]:
    values = [str(v).strip().lower() for v in rule.get(key) or []]
    setting = rule.get(f"{key}_env")
    if setting:
        values += [v.strip().lower() for v in str(env.get(setting, "")).split(",") if v.strip()]
    return values, bool(rule.get(key) or setting)


NOT_READY = "NOT READY TO SEND"


def _kind_refusal(policy: dict[str, Any], draft_class: str, subject: str) -> str:
    listed = [(name, kind) for name, kind in (policy.get("kinds") or {}).items() if isinstance(kind, dict) and draft_class in (kind.get("classes") or [])]
    if not listed:
        return ""
    for _name, kind in listed:
        if subject in (kind.get("subjects") or []) or (kind.get("subject_pattern") and re.fullmatch(kind["subject_pattern"], subject)):
            return "" if kind.get("enabled") is True else "this kind of email is not on the send gate safelist"
    return "this kind of email is not on the send gate safelist"


def check_policy(
    policy: dict[str, Any],
    draft_class: str,
    draft: dict[str, Any],
    attachments: Iterable[dict[str, Any]],
    expected_recipients: Iterable[str],
    env: Mapping[str, str] | None = None,
) -> list[str]:
    env = os.environ if env is None else env
    rule = (policy.get("classes") or {}).get(draft_class)
    if not isinstance(rule, dict):
        return [f"class {draft_class!r} is not on the approved list"]
    reasons: list[str] = []
    kind_reason = _kind_refusal(policy, draft_class, str(draft.get("subject") or "").strip())
    if kind_reason:
        reasons.append(kind_reason)
    categories = {str(c).strip().lower() for c in draft.get("categories") or []}
    if AI_DRAFTED.lower() not in categories:
        reasons.append("draft does not carry AI DRAFTED")
    subject = str(draft.get("subject") or "").strip()
    subjects = [s for s in [rule.get("subject"), *(rule.get("subjects") or [])] if s]
    if (
        subject not in subjects
        and not (rule.get("subject_prefix") and subject.startswith(rule["subject_prefix"]))
        and not (rule.get("subject_pattern") and re.fullmatch(rule["subject_pattern"], subject))
    ):
        reasons.append("subject does not match the class")
    to = _addresses(draft.get("toRecipients"))
    if _addresses(draft.get("ccRecipients")) or _addresses(draft.get("bccRecipients")):
        reasons.append("cc or bcc present")
    if not to or len(to) > int(rule.get("max_recipients", 1)):
        reasons.append("recipient count outside the class limit")
    expected = sorted({str(a).strip().lower() for a in expected_recipients or [] if str(a).strip()})
    if to != expected:
        reasons.append("recipients differ from the ones the caller declared")
    domains = [str(d).strip().lower() for d in rule.get("recipient_domains") or []]
    if domains and any(not any(a.rsplit("@", 1)[-1] == d or a.rsplit("@", 1)[-1].endswith("." + d) for d in domains) for a in to):
        reasons.append("recipient is outside the class's allowed domains")
    allowed, allowed_required = _listed(rule, "allowed_recipients", env)
    if allowed_required and (not allowed or any(a not in allowed for a in to)):
        reasons.append("recipient not on the class's own allow-list")
    body = _body_text(draft)
    if NOT_READY in " ".join(re.sub(r"<[^>]*>", " ", html.unescape(f"{subject} {body}")).split()).upper():
        reasons.append("the draft carries the NOT READY TO SEND warning")
    for pattern in policy.get("forbidden_body_patterns") or []:
        if re.search(pattern, body, flags=re.IGNORECASE):
            reasons.append("body holds placeholder or unfinished text")
            break
    hosts, hosts_required = _listed(rule, "link_hosts", env)
    if hosts_required:
        found = link_hosts_in(body)
        if not found or any(h not in hosts for h in found):
            reasons.append("body links are missing or point outside the allowed hosts")
    mail_domains, mail_required = _listed(rule, "mailto_domains", env)
    if mail_required:
        for address in re.findall(r"mailto:([^\"'<>\s?]+)", body, flags=re.IGNORECASE):
            if address.rsplit("@", 1)[-1].lower() not in mail_domains:
                reasons.append("a mailto link points outside the allowed domains")
                break
    exact = sorted(e.lower() for e in rule.get("exact_attachment_extensions") or [])
    if exact:
        files = [str(a.get("name") or "").lower() for a in attachments or [] if not a.get("isInline")]
        if sorted(os.path.splitext(n)[1] for n in files) != exact:
            reasons.append("attachments must be exactly " + " and ".join(exact) + " (inline images aside)")
    if rule.get("no_attachments") and any(not a.get("isInline") for a in attachments or []):
        reasons.append("this class carries no attachments (inline images aside)")
    names = [str(a.get("name") or "").lower() for a in attachments or []]
    for ext in rule.get("required_attachment_extensions") or []:
        if not any(n.endswith(ext.lower()) for n in names):
            reasons.append(f"missing a {ext} attachment")
    return reasons


def resolve_delay(rule: dict[str, Any], requested: Any) -> int | None:
    minimum = int(rule.get("min_delay_minutes", COUNTDOWN_MINUTES))
    try:
        minutes = COUNTDOWN_MINUTES if requested in (None, "") else int(requested)
    except (TypeError, ValueError):
        return None
    return minutes if minimum <= minutes <= 60 else None


def resolve_sends_at(rule: dict[str, Any], now: dt.datetime, requested: Any = None) -> dt.datetime | None:
    held = rule.get("send_at_local")
    if isinstance(held, dict):
        from zoneinfo import ZoneInfo

        zone = ZoneInfo(str(held.get("tz") or "Europe/London"))
        earliest = now + dt.timedelta(minutes=int(rule.get("min_delay_minutes", COUNTDOWN_MINUTES)))
        day = earliest.astimezone(zone).date()
        for _ in range(3):
            due = dt.datetime.combine(day, dt.time(int(held.get("hour", 8))), tzinfo=zone)
            if due >= earliest:
                return due.astimezone(dt.timezone.utc)
            day += dt.timedelta(days=1)
        return None
    minutes = resolve_delay(rule, requested)
    return None if minutes is None else now + dt.timedelta(minutes=minutes)


def verify_signature(secret: bytes, body: bytes, signature: str, timestamp: str, now: dt.datetime) -> bool:
    try:
        sent = dt.datetime.fromtimestamp(int(timestamp), tz=dt.timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return False
    if abs((now - sent).total_seconds()) > MAX_SKEW_SECONDS:
        return False
    expected = hmac.new(secret, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(signature or ""))


def tick(
    armed_hash: str,
    current_hash: str | None,
    sends_at: dt.datetime,
    now: dt.datetime,
    stopped: bool = False,
) -> tuple[str, int, str]:
    if current_hash is None:
        return "cancel", 0, "draft is gone"
    if stopped:
        return "cancel", 0, "SEND STOPPED was set on the draft"
    if not hmac.compare_digest(armed_hash, current_hash):
        return "cancel", 0, "content changed since it was armed"
    seconds = (sends_at - now).total_seconds()
    if seconds < -LATE_GRACE_SECONDS:
        return "cancel", 0, "past its due time (the gate was not running)"
    if seconds <= 0:
        return "send", 0, ""
    return "wait", max(1, -(-int(seconds) // 60)), ""



DEDUPE_PARTITION = "dedupe"
ONCE_PER_CLIENT_SUBJECTS = frozenset({"letter of authority & statement for signature"})
DEDUPE_EXEMPT_CLASSES = frozenset({"send-gate-self-test"})
HOLDING_STATES = frozenset({"counting", "sending", "sent"})


def dedupe_key(draft_class: str, draft: dict[str, Any], round_hint: Any = None) -> str:
    if draft_class in DEDUPE_EXEMPT_CLASSES:
        return ""
    subject = " ".join(str(draft.get("subject") or "").split()).lower()
    parts = [str(draft_class), subject, ",".join(_addresses(draft.get("toRecipients")))]
    if subject not in ONCE_PER_CLIENT_SUBJECTS:
        parts.append("round=" + (str(round_hint).strip() if round_hint not in (None, "") else "?"))
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:40]


def claim_dedupe(key: str, draft_id: str, *, create, read, status_of, take) -> str:
    if not key:
        return ""
    if create(key, draft_id):
        return ""
    holder, token = read(key)
    if holder == draft_id:
        return ""
    state = status_of(holder) if holder else ""
    if state in HOLDING_STATES:
        verb = {"counting": "counting down to send", "sending": "being sent", "sent": "already sent"}[state]
        return f"this email is {verb} for this client from another draft, so it is not sent twice"
    if not take(key, draft_id, token):
        return "another draft of this email was armed at the same moment, so this one is not"
    return ""
