from __future__ import annotations

from typing import Any

CHILDREN_APPLICATION_FEE = "£270"
APPLICATION_ON_NOTICE_FEE = "£195"
APPLICATION_WITHOUT_NOTICE_FEE = "£62"


def account_number(pba_number: str) -> str:
    return "".join(str(pba_number or "").split())


def our_reference(company_reference: str, client_full_name: str) -> str:
    ref, name = str(company_reference or "").strip(), str(client_full_name or "").strip()
    return f"{ref}-{name}" if ref and name else ""


def values(ctx: Any, *, fee: str = CHILDREN_APPLICATION_FEE) -> dict[str, str]:
    from firm_profile import load_profile
    from onboarding.pipeline import court_common as cc

    profile = load_profile()
    return {
        "FEE": fee,
        "SOLICITOR_NAME": profile.legal_rep_name,
        "PBA_NUMBER": account_number(profile.pba_number),
        "OUR_REFERENCE": our_reference(getattr(ctx, "company_reference", ""), cc.first_last_name(ctx.client_name)),
        "PARTIES": cc.case_name(ctx),
    }
