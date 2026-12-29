from __future__ import annotations

from typing import Any

from counsel import reply_reader as rr

_DOMAIN = "the sender's domain"


def counsel_names(*texts: str) -> list[str]:
    return rr.titled_names(*texts)


def counsel_name(*texts: str) -> str:
    kept = counsel_names(*texts)
    return kept[0] if len(kept) == 1 else ""


def chambers_name(domain: str) -> str:
    return rr.chambers_from_domain(domain)


def _stored_names(reply: dict[str, Any]) -> list[str]:
    return [n.strip() for n in str(reply.get("counsel_names") or "").split(";") if n.strip()]


def propose(reply: dict[str, Any], *, parties: set[str] | frozenset[str] = frozenset()) -> dict[str, Any] | None:
    read = rr.read(subject=str(reply.get("subject") or ""), summary=str(reply.get("summary") or ""), sender_domain=str(reply.get("sender_domain") or ""))
    in_summary = [n for n in read["counsel_names"] if n.split()[-1].lower() not in parties]
    in_body = [n for n in _stored_names(reply) if n.split()[-1].lower() not in parties]
    names = rr.distinct(in_summary + in_body)
    counsel = names[0] if len(names) == 1 else ""
    unsure = len(names) > 1
    counsel_from = "the reply's summary or subject" if in_summary else "the reply's acceptance wording"
    chambers, chambers_from = read["chambers"], read["chambers_from"]
    if not chambers and str(reply.get("chambers_name") or "").strip():
        chambers, chambers_from = str(reply["chambers_name"]).strip(), "the reply's signature"
    if not counsel and not chambers and not unsure:
        return None
    evidence = []
    if counsel:
        evidence.append(f"counsel: named in {counsel_from}")
    if chambers:
        evidence.append("chambers: the only chambers listed on the sender's domain" if chambers_from == _DOMAIN else f"chambers: named in {chambers_from}")
    if unsure:
        evidence.append("counsel: the reply names more than one person")
    return {"counsel": counsel, "chambers": chambers, "evidence": evidence, "unsure": unsure}
