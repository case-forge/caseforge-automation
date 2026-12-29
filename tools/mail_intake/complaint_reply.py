#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from email_sorter_common import REFERRAL_SOURCE_ADDRESSES, automatic_reply_reasons, is_auto_reply, is_firm_sent
from vergil import attention_store, auto_flags

_FORWARD_RE = re.compile(r"^\s*(?:fwd?|fw)\s*:", re.IGNORECASE)
REPLY_REASON = "We replied on {date}"


def _when(value: Any) -> dt.datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)


def _recipient_domains(message: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for field in ("toRecipients", "ccRecipients"):
        for row in message.get(field) or []:
            address = str((((row or {}).get("emailAddress")) or {}).get("address") or "").strip().lower()
            if "@" in address:
                out.add(address.rsplit("@", 1)[1])
    return out


def is_reply_to(message: dict[str, Any], item: dict[str, Any]) -> bool:
    conversation = str(item.get("conversation_id") or "").strip()
    if not conversation or str(message.get("conversationId") or "").strip() != conversation:
        return False
    if message.get("isDraft") or not is_firm_sent(message):
        return False
    subject = str(message.get("subject") or "")
    if _FORWARD_RE.match(subject) or is_auto_reply(subject) or automatic_reply_reasons(message):
        return False
    domain = str(item.get("sender_domain") or "").strip().lower()
    if not domain or domain not in _recipient_domains(message):
        return False
    sent = _when(message.get("sentDateTime") or message.get("receivedDateTime"))
    received = _when(item.get("received_utc"))
    return bool(sent and received and sent > received)


def close_on_reply(message: dict[str, Any], *, now: dt.datetime | None = None) -> list[str]:
    try:
        conversation = str(message.get("conversationId") or "").strip()
        if not conversation or message.get("isDraft") or not is_firm_sent(message):
            return []
        closed: list[str] = []
        candidates = list(attention_store.conversation_items(conversation, kind="complaint", status="open"))
        candidates += list(attention_store.conversation_items(conversation, kind="switchboard", status="open"))
        candidates += [
            item for item in attention_store.conversation_items(conversation, kind="update", status="open")
            if str(item.get("label") or "").strip() in REFERRAL_SOURCE_ADDRESSES
        ]
        for item in candidates:
            if not is_reply_to(message, item):
                continue
            sent = str(message.get("sentDateTime") or message.get("receivedDateTime") or "")
            reason = REPLY_REASON.format(date=(_when(sent) or dt.datetime.now(dt.timezone.utc)).date().isoformat())
            if attention_store.close_replied(item["item_id"], reason, sent, now=now):
                closed.append(item["item_id"])
                auto_flags.on_attention_completed(item)
        return closed
    except Exception:
        return []


def reopen_on_inbound(message: dict[str, Any]) -> list[str]:
    try:
        conversation = str(message.get("conversationId") or "").strip()
        if not conversation or message.get("isDraft") or is_firm_sent(message):
            return []
        subject = str(message.get("subject") or "")
        if is_auto_reply(subject) or automatic_reply_reasons(message):
            return []
        arrived = _when(message.get("receivedDateTime"))
        if arrived is None:
            return []
        reopened: list[str] = []
        done = list(attention_store.conversation_items(conversation, kind="complaint", status="done"))
        done += list(attention_store.conversation_items(conversation, kind="switchboard", status="done"))
        for item in done:
            replied = _when(item.get("reply_sent_utc"))
            if replied is None or not str(item.get("done_reason") or "").startswith("We replied on"):
                continue
            if arrived > replied and attention_store.reopen(item["item_id"]):
                reopened.append(item["item_id"])
                matter = str(item.get("matter_id") or "").strip()
                if matter and item.get("kind") != "switchboard":
                    auto_flags.raise_flag(matter, auto_flags.COMPLAINT_REASON)
        return reopened
    except Exception:
        return []


def close_if_already_replied(client: Any, message: dict[str, Any], *, now: dt.datetime | None = None) -> list[str]:
    try:
        conversation = str(message.get("conversationId") or "").strip()
        if not conversation:
            return []
        rows = client.graph(
            "GET",
            client.mailbox_path("/messages"),
            params={
                "$filter": f"conversationId eq '{conversation.replace(chr(39), chr(39) * 2)}'",
                "$select": "id,subject,from,sender,toRecipients,ccRecipients,isDraft,conversationId,sentDateTime,receivedDateTime,parentFolderId",
                "$top": "50",
            },
        )
        closed: list[str] = []
        for found in (rows or {}).get("value", []):
            if isinstance(found, dict):
                closed += close_on_reply(found, now=now)
        return closed
    except Exception:
        return []
