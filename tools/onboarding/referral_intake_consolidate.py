#!/usr/bin/env python3
"Case-flow onboarding, the ``unpack`` step: consolidate a matter's loose"
from __future__ import annotations

import argparse
import base64
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import graph_files
from billing import billing_items, letter_notes
from billing.billing_items import record_item
from mail_attachments import extracted_zip_members


def _find_root_files(matter_path: str, surname: str, access_token: str) -> dict[str, dict[str, Any] | None]:
    listing = graph_files.list_children(matter_path, access_token=access_token)
    intro: dict[str, Any] | None = None
    docs_zip: dict[str, Any] | None = None
    surname_lower = surname.lower()
    for item in listing["value"]:
        if item.get("folder"):
            continue
        name = str(item.get("name") or "")
        lower = name.lower()
        if lower.startswith(f"intro.{surname_lower}"):
            intro = item
        elif lower.endswith(".zip") and "docs" in lower:
            docs_zip = item
    return {"intro": intro, "docs_zip": docs_zip}


def consolidate(
    matter_path: str,
    surname: str,
    *,
    matter_id: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    surname_upper = surname.upper()
    access_token = graph_files.token()
    found = _find_root_files(matter_path, surname, access_token)
    result: dict[str, Any] = {
        "matter_path": matter_path,
        "surname": surname_upper,
        "extracted": [],
        "moved": [],
        "billed": None,
    }

    if not found["intro"] and not found["docs_zip"]:
        result["note"] = "no loose intro/DOCS files found at matter root -- nothing to do"
        return result

    prelim = f"{matter_path}/Preliminary-Docs-{surname_upper}"
    laa_evidence = f"{matter_path}/LAA-Evidence-{surname_upper}"

    with tempfile.TemporaryDirectory(prefix="referral-intake-") as tmp:
        tmp_path = Path(tmp)

        docs_item = found["docs_zip"]
        if docs_item:
            name = str(docs_item["name"])
            if not dry_run:
                local = tmp_path / name
                graph_files.download(f"{matter_path}/{name}", local, access_token=access_token)
                zip_b64 = base64.b64encode(local.read_bytes()).decode("ascii")
                members = extracted_zip_members({"name": name, "content_bytes": zip_b64})
                for member in members:
                    member_name = str(member["relative_path"]).replace("/", " - ")
                    dest_folder = laa_evidence if member["finance_evidence"] else prelim
                    member_local = tmp_path / member_name
                    member_local.write_bytes(base64.b64decode(member["content_bytes"]))
                    saved_at, _item = graph_files.upload_never_replacing(
                        member_local, f"{dest_folder}/{member_name}", access_token=access_token, marker="referral"
                    )
                    result["extracted"].append({"name": saved_at.rpartition("/")[2], "to": dest_folder, "source_archive": name})
            else:
                result["extracted"].append({"name": name, "to": "<zip members, not extracted in dry-run>"})

        referral_pages: int | None = None
        if found["intro"] and not dry_run:
            try:
                intro_local = tmp_path / "referral-intro.pdf"
                graph_files.download(f"{matter_path}/{found['intro']['name']}", intro_local, access_token=access_token)
                referral_pages = letter_notes.pages_of_pdf(intro_local.read_bytes())
            except Exception:
                referral_pages = None

        for item in (found["intro"], docs_item):
            if not item:
                continue
            name = str(item["name"])
            if not dry_run:
                graph_files.move_item(f"{matter_path}/{name}", f"{prelim}/{name}", access_token)
            result["moved"].append({"name": name, "to": prelim})

    if not dry_run:
        work_id = f"referral:{matter_id}"[:64]
        if not billing_items.item_id_for_work(matter_id, work_id, "routine_letter_in"):
            row = record_item(
                matter_id=matter_id,
                item_date=datetime.now(timezone.utc).strftime("%d.%m.%y"),
                category="routine_letter_in",
                description="Referral form received",
                work_id=work_id,
                party="client",
            )
            result["billed"] = row["item_id"]
            letter_notes.record_for_letter_item(
                letter_item=row, direction="in", dedupe_key=work_id, pages=referral_pages, party="client", client_name=surname_upper,
            )

    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matter_path", help="OneDrive path of the matter root, e.g. 'Company_Data/.../Clients - Alex/Jane Ashtest'.")
    parser.add_argument("surname", help="Client surname, used for subfolder names (case-insensitive).")
    parser.add_argument("--matter-id", required=True, help="caseforge-clientdb matter id, for the billing entry.")
    parser.add_argument("--dry-run", action="store_true", help="Report what would move/extract without writing anything.")
    args = parser.parse_args(argv)

    result = consolidate(args.matter_path, args.surname, matter_id=args.matter_id, dry_run=args.dry_run)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
