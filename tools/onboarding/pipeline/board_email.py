from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from onboarding.pipeline import sent_watch


@dataclass(frozen=True)
class EmailKind:
    name: str
    draft: Callable[..., dict[str, Any]]
    mail_class: str


def _page(matter_id: str, **options: Any) -> dict[str, Any]:
    from amend_board import build

    return build.draft_email(matter_id, **options)


KINDS: dict[str, EmailKind] = {"board": EmailKind("board", _page, sent_watch.CLASS_STATEMENT_TO_CLIENT)}
DEFAULT = "board"


def arm(ctx: Any, report: dict[str, Any], *, step: str, watch_round: int, mail_class: str = sent_watch.CLASS_STATEMENT_TO_CLIENT) -> bool:
    if not (report.get("gate_fit") and report.get("draft_id")):
        return False
    from agents.onboarding_loa import graph_mail_client_from_env
    from onboarding.pipeline import court_common as cc

    cc._watch_draft(
        ctx, graph_mail_client_from_env(), {"internetMessageId": report.get("message_id", ""), "webLink": report.get("web_link", "")},
        str(report["draft_id"]), str(report.get("subject") or ""), [ctx.email], auto_send=True, step=step, round_no=watch_round, mail_class=mail_class,
    )
    return True


def make(ctx: Any, *, step: str, watch_round: int, kind: str = DEFAULT, **options: Any) -> dict[str, Any]:
    entry = KINDS[kind]
    report = entry.draft(str(ctx.matter_id), **options)
    arm(ctx, report, step=step, watch_round=watch_round, mail_class=entry.mail_class)
    return report
