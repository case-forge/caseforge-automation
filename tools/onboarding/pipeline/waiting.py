from __future__ import annotations

import logging
import time
from typing import Any, Callable, Mapping

CLIENT, COURT, COUNSEL = "client", "court", "counsel"
STATES = (CLIENT, COURT, COUNSEL)
FLAGS = {CLIENT: "waiting_client", COURT: "waiting_court", COUNSEL: "waiting_counsel"}
LABELS = {CLIENT: "WAITING FOR CLIENT", COURT: "WAITING FOR COURT", COUNSEL: "WAITING FOR COUNSEL"}
REASON = "Case flow: nothing to do until they reply"
SET_BY = "Case flow"
log = logging.getLogger(__name__)
SENT_TTL_SECONDS = 600
_SENT: dict[str, tuple[float, bool]] = {}

_CLIENT_NOT_APPROVED = ("Used only once the client has approved", "Not needed: the client signs the statement through the link")
_COURT_WAITING = "Waiting for the court's reply"
_COUNSEL_ASKED = "Counsel request sent"


def _status(views: Mapping[str, Mapping[str, Any]], key: str) -> str:
    return str((views.get(key) or {}).get("status") or "")


def _summary(views: Mapping[str, Mapping[str, Any]], key: str) -> str:
    return str((views.get(key) or {}).get("summary") or "")


def _awaiting_counsel(views: Mapping[str, Mapping[str, Any]]) -> bool:
    return _status(views, "book_counsel") == "blocked" and _summary(views, "book_counsel").startswith(_COUNSEL_ASKED)


def _awaiting_court(views: Mapping[str, Mapping[str, Any]]) -> bool:
    return (
        _status(views, "court_email") == "done"
        and _status(views, "court_reply") == "blocked"
        and _summary(views, "court_reply").startswith(_COURT_WAITING)
    )


def _awaiting_client(views: Mapping[str, Mapping[str, Any]], email_sent: Callable[[], bool] | None) -> bool:
    if _status(views, "email") != "done":
        return False
    if _status(views, "court_pack") == "done" or _status(views, "amend") not in ("", "not_needed"):
        return False
    if _status(views, "ws_sign") != "not_needed" or not _summary(views, "ws_sign").startswith(_CLIENT_NOT_APPROVED):
        return False
    if (views.get("email") or {}).get("outside"):
        return True
    try:
        return bool(email_sent and email_sent())
    except Exception:
        log.warning("waiting: Sent Items could not be read for the client pack email")
        return False


def derive(views: Mapping[str, Mapping[str, Any]], *, email_sent: Callable[[], bool] | None = None) -> str:
    if _awaiting_counsel(views):
        return COUNSEL
    if _awaiting_court(views):
        return COURT
    if _awaiting_client(views, email_sent):
        return CLIENT
    return ""


def label(state: str) -> str:
    return LABELS.get(state, "")


def sent_check(matter_id: str, ctx: Any) -> Callable[[], bool]:

    def check() -> bool:
        from onboarding.pipeline import sent_evidence

        hit = _SENT.get(str(matter_id))
        if hit and time.monotonic() - hit[0] < SENT_TTL_SECONDS:
            return hit[1]
        sent = "email" in (sent_evidence.sent_evidence(matter_id, ctx=ctx) or {})
        _SENT[str(matter_id)] = (time.monotonic(), sent)
        return sent

    return check


def refresh(matter_id: str, state: str, *, db_path: Any = None) -> None:
    try:
        from vergil import client_edits

        for which, flag in FLAGS.items():
            client_edits.set_flag(
                matter_id=str(matter_id),
                flag_name=flag,
                is_set=which == state,
                set_by=SET_BY,
                reason=REASON if which == state else "",
                only_if_reason=REASON if which != state else "",
                db_path=db_path,
            )
    except Exception:
        log.warning("waiting: the flags for matter %s could not be written", matter_id)


def state_of_flags(flags: Mapping[str, Any]) -> str:
    for which in reversed(STATES):
        if flags.get(FLAGS[which]):
            return which
    return ""
