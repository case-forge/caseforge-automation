from __future__ import annotations

import json
import re
from pathlib import Path

import email_sorter_common as esc
import firm_pack
import firm_profile

ROOT = Path(__file__).resolve().parents[1]
SORTER_FILES = ("tools/email_sorter_common.py", "tools/mail_intake/classifier.py", "tools/mail_intake/prospect_queue.py",
                "tools/mail_intake/worker_mail.py", "tools/documents/file_rename_planner.py")


def _routing() -> dict:
    return json.loads(firm_pack.path("context", "email-routing-rules.json").read_text(encoding="utf-8"))


def test_the_sorter_reads_the_firms_chambers_and_referrers_from_its_pack():
    rules = _routing()
    assert rules["chambers_domains"] and rules["referralpartner_addresses"]
    assert list(esc.CHAMBERS_DOMAINS._base) == rules["chambers_domains"]
    assert list(esc.REFERRALPARTNER_ADDRESSES._base) == rules["referralpartner_addresses"]


def test_no_firm_or_chambers_domain_is_typed_in_the_sorter_code():
    profile = firm_profile.load_base_profile()
    firms_own = {*profile.firm_domains, *_routing()["chambers_domains"], *_routing()["referralpartner_addresses"]}
    found = []
    for name in SORTER_FILES:
        code = "\n".join(line for line in (ROOT / name).read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#"))
        quoted = set(re.findall(r"[\"']([^\"'\s]+\.[a-z.]+)[\"']", code))
        found += [f"{name}: {value}" for value in quoted if value.lower() in firms_own or value.split("@")[-1].lower() in firms_own]
    assert found == []


def test_the_signing_service_address_is_the_profiles():
    assert tuple(esc.DOCUMENSO_ADDRESSES._base) == (firm_profile.load_base_profile().signing.notify_from,)
