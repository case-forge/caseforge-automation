from __future__ import annotations

import hashlib
import hmac
import json
import os
import datetime as dt
import time
import urllib.error
import urllib.request
from typing import Any, Callable

URL_ENV = "SEND_GATE_ARM_URL"
DEFAULT_URL = "https://send-gate.invalid/api/arm"


class NotConfigured(RuntimeError):
    pass


ARM_VAULT = "caseforge-send-kv-01"
ARM_SECRET = "send-gate-arm-key"


def vault_key_loader() -> str:
    import load_kv_secrets

    _name, value, error = load_kv_secrets._fetch_secret_sdk(ARM_VAULT, ARM_SECRET)
    if value:
        return value
    kind = (error or "empty").split(":", 1)[0]
    raise NotConfigured(f"the arm key could not be read from the key vault ({kind})")


def default_key_loader() -> str:
    return vault_key_loader()


def arm_url() -> str:
    return os.environ.get(URL_ENV, "").strip() or DEFAULT_URL


def sign(key: str, timestamp: str, body: bytes) -> str:
    return hmac.new(key.encode("utf-8"), timestamp.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()


def _post(url: str, body: bytes, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
    request = urllib.request.Request(url, data=body, headers={**headers, "Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            status, raw = reply.status, reply.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}


def arm(
    draft_id: str,
    draft_class: str,
    expected_recipients: list[str],
    matter_id: str,
    *,
    key_loader: Callable[[], str] | None = None,
    post: Callable[[str, bytes, dict[str, str]], tuple[int, dict[str, Any]]] | None = None,
    now: float | None = None,
    db_path: Any = None,
) -> dict[str, Any]:
    from onboarding.pipeline import sent_watch

    key = (key_loader or default_key_loader)()
    if not key:
        raise NotConfigured("the arm key is empty")
    body = json.dumps(
        {"draft_id": str(draft_id), "draft_class": str(draft_class), "expected_recipients": [str(r) for r in expected_recipients], "matter_id": str(matter_id),
         "round": sent_watch.round_of(draft_id, db_path=db_path)},
        separators=(",", ":"),
    ).encode("utf-8")
    timestamp = str(int(now if now is not None else time.time()))
    headers = {"X-Gate-Timestamp": timestamp, "X-Gate-Signature": sign(key, timestamp, body)}
    status, data = (post or _post)(arm_url(), body, headers)
    if status in (202, 409):
        sends_at = str(data.get("sends_at") or data.get("due") or "")
        sent_watch.record_armed(draft_id, sends_at=sends_at, note="already armed" if status == 409 else "armed", db_path=db_path)
        return {"state": "already_armed" if status == 409 else "armed", "sends_at": sends_at}
    if status == 422:
        reasons = data.get("reasons") or data.get("reason") or []
        reasons = [str(r) for r in reasons] if isinstance(reasons, list) else [str(reasons)]
        sent_watch.record_arm_refused(draft_id, "; ".join(reasons) or "refused", db_path=db_path)
        return {"state": "refused", "reasons": reasons}
    if status == 401:
        sent_watch.record_arm_refused(draft_id, "the gate did not accept the request signature (it holds a different arm key; after a key rotation change SEND_GATE_REFRESH_STAMP on the gate, a restart is not enough)", db_path=db_path)
        return {"state": "unauthorised"}
    sent_watch.record_arm_refused(draft_id, f"the gate answered {int(status)}", db_path=db_path)
    return {"state": "error", "status": int(status)}


UNFINISHED = "it still holds something to fill in, so it carries the NOT READY TO SEND warning and only a person can send it"


def _log(matter_id: str, step: str, text: str, db_path: Any) -> None:
    from onboarding import pipeline as pl
    from onboarding.pipeline import sent_watch

    if sent_watch.is_pending(matter_id):
        return
    try:
        pl.log_event(str(matter_id), step, "info", text[:300], "Case flow", pl.get_mode(db_path=db_path), db_path=db_path)
    except Exception:
        pass


def graph_set_leaving_soon(draft_id: str) -> None:
    from graph_mail_safe_ops import mark_leaving_soon
    from onboarding.pipeline import court_common as cc

    mark_leaving_soon(cc.mail_client(), draft_id)


def _label_leaving_soon(matter_id: str, step: str, draft_id: str, labeller: Callable[[str], None] | None, db_path: Any) -> None:
    try:
        (labeller or graph_set_leaving_soon)(draft_id)
    except Exception as exc:
        _log(matter_id, step, f"Armed with the send gate, but LEAVING SOON could not be put on the draft ({type(exc).__name__}). It still sends.", db_path)


def enabled(matter_id: str = "", *, db_path: Any = None) -> bool:
    try:
        from onboarding import pipeline as pl
        from onboarding.pipeline import sent_watch

        if sent_watch.is_pending(matter_id):
            return pl.get_mode(db_path=db_path) == "auto"
        return pl.effective_mode(str(matter_id), db_path=db_path) == "auto"
    except Exception:
        return False


def arm_if_enabled(
    matter_id: str,
    step: str,
    draft_id: str,
    draft_class: str,
    recipients: list[str],
    *,
    key_loader: Callable[[], str] | None = None,
    post: Callable[[str, bytes, dict[str, str]], tuple[int, dict[str, Any]]] | None = None,
    now: float | None = None,
    db_path: Any = None,
    labeller: Callable[[str], None] | None = None,
    always: bool = False,
    subject: str = "",
) -> dict[str, Any] | None:
    if not draft_id or not (always or enabled(matter_id, db_path=db_path)):
        return None
    from onboarding.pipeline import send_gate_safelist

    if not send_gate_safelist.allows(draft_class, subject, db_path=db_path):
        return None
    from onboarding.pipeline import board_sink

    if board_sink.left_ids([str(matter_id)], db_path=db_path):
        return None
    from onboarding import pipeline as pl
    from onboarding.pipeline import send_guard, sent_watch

    why = ""
    result: dict[str, Any] | None = None
    claimed = False
    try:
        mine = [r for r in sent_watch.open_rows(db_path=db_path) if r["draft_id"] == draft_id]
        if any(UNFINISHED in str(r.get("arm_note") or "") for r in mine):
            return {"state": "refused", "reasons": [UNFINISHED]}
        if any(r.get("armed_utc") for r in mine):
            return None
        why = send_guard.claim(draft_id, recipients, db_path=db_path)
        if not why:
            claimed = True
            result = arm(draft_id, draft_class, recipients, matter_id, key_loader=key_loader, post=post, now=now, db_path=db_path)
            if result["state"] in ("armed", "already_armed"):
                _label_leaving_soon(matter_id, step, draft_id, labeller, db_path)
                _log(matter_id, step, f"Armed with the send gate: draft {sent_watch.short_id(draft_id)} sends itself at {result.get('sends_at') or 'the end of the countdown'} unless the draft is changed or SEND STOPPED is put on it.", db_path)
                return result
            why = "; ".join(result.get("reasons") or []) or {"unauthorised": "the gate did not accept the request", "error": "the gate did not answer as expected"}.get(result["state"], result["state"])
    except NotConfigured as exc:
        why = str(exc)
        result = None
    except Exception as exc:
        why, result = f"the gate could not be reached ({type(exc).__name__})", None
    if why and not claimed:
        try:
            sent_watch.record_arm_refused(draft_id, why)
        except Exception:
            pass
    elif claimed:
        send_guard.release(draft_id, db_path=db_path)
    _log(matter_id, step, f"Auto-send was not armed: draft {sent_watch.short_id(draft_id)}: {why}", db_path)
    return result


def arm_new_client_pack(
    pending_ref: str,
    draft_id: str,
    subject: str,
    client_email: str,
    *,
    web_link: str = "",
    key_loader: Callable[[], str] | None = None,
    post: Callable[[str, bytes, dict[str, str]], tuple[int, dict[str, Any]]] | None = None,
    labeller: Callable[[str], None] | None = None,
    db_path: Any = None,
) -> dict[str, Any] | None:
    from onboarding.pipeline import sent_watch

    if not sent_watch.is_pending(pending_ref) or subject not in sent_watch.NEW_CLIENT_PACK_SUBJECTS or not str(client_email).strip():
        return None
    try:
        sent_watch.record_draft(
            pending_ref, "new_client_pack", 0, draft_id, "", subject, [client_email.strip()],
            class_=sent_watch.CLASS_NEW_CLIENT_PACK, web_link=web_link, auto_send=True, db_path=db_path,
        )
    except Exception as exc:
        return {"state": "refused", "reasons": [f"the draft could not be recorded ({type(exc).__name__})"]}
    return arm_if_enabled(
        pending_ref, "new_client_pack", draft_id, sent_watch.CLASS_NEW_CLIENT_PACK, [client_email.strip()],
        key_loader=key_loader, post=post, labeller=labeller, db_path=db_path, always=True, subject=subject,
    )


ARM_PENDING_MAX_AGE_HOURS = 24


def arm_pending(
    *,
    now: dt.datetime | None = None,
    key_loader: Callable[[], str] | None = None,
    post: Callable[[str, bytes, dict[str, str]], tuple[int, dict[str, Any]]] | None = None,
    labeller: Callable[[str], None] | None = None,
    db_path: Any = None,
) -> dict[str, Any]:
    from onboarding.pipeline import sent_watch

    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    cutoff = now - dt.timedelta(hours=ARM_PENDING_MAX_AGE_HOURS)
    rows = []
    for row in sent_watch.open_rows(auto_send_only=True, db_path=db_path):
        try:
            fresh = sent_watch._parse(row["created_utc"]) >= cutoff
        except ValueError:
            continue
        if fresh and not row.get("armed_utc") and not row.get("arm_note"):
            rows.append(row)
    out: dict[str, Any] = {"pending": len(rows), "armed": 0, "waiting_for_key": 0, "other": 0}
    if not rows:
        return out
    try:
        key = (key_loader or default_key_loader)()
    except NotConfigured:
        out["waiting_for_key"] = len(rows)
        return out
    for row in rows:
        result = arm_if_enabled(
            row["matter_id"], row["step"], row["draft_id"], row["class"], list(row["recipients"]),
            key_loader=lambda: key, subject=str(row.get("subject") or ""), post=post, now=now.timestamp(), labeller=labeller, db_path=db_path,
        )
        if result and result.get("state") in ("armed", "already_armed"):
            out["armed"] += 1
        else:
            out["other"] += 1
    return out


def sync_matter(
    matter_id: str,
    *,
    key_loader: Callable[[], str] | None = None,
    post: Callable[[str, bytes, dict[str, str]], tuple[int, dict[str, Any]]] | None = None,
    labeller: Callable[[str], None] | None = None,
    stopper: Callable[[str], None] | None = None,
    db_path: Any = None,
) -> dict[str, int]:
    from onboarding.pipeline import sent_watch

    out = {"armed": 0, "stopped": 0}
    mid = str(matter_id)
    try:
        rows = [r for r in sent_watch.open_rows(db_path=db_path) if r["matter_id"] == mid and r["class"] == sent_watch.CLASS_STATEMENT_TO_CLIENT]
        auto = enabled(mid, db_path=db_path)
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=ARM_PENDING_MAX_AGE_HOURS)
        for row in rows:
            if auto:
                try:
                    fresh = sent_watch._parse(row["created_utc"]) >= cutoff
                except ValueError:
                    continue
                if row.get("armed_utc") or row.get("arm_note") or not row.get("auto_send") or not fresh:
                    continue
                result = arm_if_enabled(mid, row["step"], row["draft_id"], row["class"], list(row["recipients"]), key_loader=key_loader, post=post, labeller=labeller, db_path=db_path, subject=str(row.get("subject") or ""))
                if result and result.get("state") in ("armed", "already_armed"):
                    out["armed"] += 1
            elif row.get("armed_utc"):
                (stopper or sent_watch.graph_set_stopped)(row["draft_id"])
                sent_watch.mark_stopped(row["draft_id"], "Case flow was switched to Manual", db_path=db_path)
                _log(mid, row["step"], f"Auto-send stopped: draft {sent_watch.short_id(row['draft_id'])} will not leave, because Case flow was switched to Manual.", db_path)
                out["stopped"] += 1
    except Exception:
        pass
    return out


def sync_all(**kwargs: Any) -> dict[str, int]:
    from onboarding.pipeline import sent_watch

    total = {"armed": 0, "stopped": 0}
    try:
        matters = sorted({r["matter_id"] for r in sent_watch.open_rows(db_path=kwargs.get("db_path")) if r["class"] == sent_watch.CLASS_STATEMENT_TO_CLIENT})
    except Exception:
        return total
    for mid in matters:
        got = sync_matter(mid, **kwargs)
        total["armed"] += got["armed"]
        total["stopped"] += got["stopped"]
    return total
