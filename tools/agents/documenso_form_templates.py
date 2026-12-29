#!/usr/bin/env python3
"Long-lived Documenso templates for the onboarding forms, callable on the fly."

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping

TOOLS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from agents import documenso_envelopes as de
import firm_pack

FORMS_DIR = firm_pack.path("templates", "New Client Templates", "Documenso Forms")

FORMS: dict[str, str] = {
    "loa": "Letter of Authority",
    "new-client": "New Client Form",
    "respondent": "Opponent Info Form",
    "legal-aid": "Legal Aid Info Form",
}

PACKS: dict[str, tuple[str, tuple[str, ...]]] = {
    "ncf-loa": ("New Client Form + Letter of Authority", ("new-client", "loa")),
    "ncf-loa-rif": (
        "New Client Form + Letter of Authority + Opponent Info Form",
        ("new-client", "loa", "respondent"),
    ),
}

PLACEHOLDER_EMAIL = "recipient.1@documenso.com"

FORM_KEY_PREFIX = "caseforge-form:"
PACK_KEY_PREFIX = "caseforge-pack:"


def _stem(form: str) -> str:
    if form in FORMS:
        return FORMS[form]
    if form in FORMS.values():
        return form
    raise de.DocumensoError(f"Unknown form {form!r}; expected one of {sorted(FORMS)}.")


def load_form(form: str) -> tuple[dict[str, Any], bytes]:
    "The built field map and PDF for ``form``. Run the builder first."
    stem = _stem(form)
    manifest_path = FORMS_DIR / f"{stem}.fields.json"
    pdf_path = FORMS_DIR / f"{stem}.pdf"
    if not manifest_path.exists() or not pdf_path.exists():
        raise de.DocumensoError(
            f"{stem}: built files missing; run tools/documents/build_documenso_forms.py first."
        )
    return json.loads(manifest_path.read_text(encoding="utf-8")), pdf_path.read_bytes()


def list_templates(*, token: str | None = None) -> list[dict[str, Any]]:
    listing = de._api("GET", "/api/v1/templates", token=token or de.api_token())
    return [row for row in listing.get("templates") or [] if isinstance(row, Mapping)]


def find_template_id(title: str, *, token: str | None = None) -> int | None:
    for row in list_templates(token=token):
        if row.get("title") == title:
            return int(row["id"])
    return None


def form_key(form: str) -> str:
    stem = _stem(form)
    return FORM_KEY_PREFIX + next(short for short, name in FORMS.items() if name == stem)


def pack_key(pack: str) -> str:
    _pack(pack)
    return PACK_KEY_PREFIX + pack


def _key_for(name: str) -> str:
    return pack_key(name) if name in PACKS else form_key(name)


def find_template_by_key(key: str, *, token: str | None = None) -> int | None:
    rows = [row for row in list_templates(token=token) if row.get("externalId") == key]
    if len(rows) > 1:
        ids = sorted(int(row["id"]) for row in rows)
        raise de.DocumensoError(f"Documenso templates {ids} all carry key {key!r}; keep one.")
    return int(rows[0]["id"]) if rows else None


def _set_key(template_id: int, key: str, *, token: str) -> None:
    updated = de._api(
        "POST", "/api/v2/template/update", token=token, json_body={"templateId": template_id, "data": {"externalId": key}}
    )
    if updated.get("externalId") != key:
        raise de.DocumensoError(f"Documenso did not store key {key!r} on template {template_id}.")


def _standing_template_id(key: str, title: str, *, token: str) -> int | None:
    "The template that carries ``key``; failing that, a lone unkeyed template"
    rows = list_templates(token=token)
    keyed = [row for row in rows if row.get("externalId") == key]
    if len(keyed) > 1:
        raise de.DocumensoError(f"Documenso templates {sorted(int(r['id']) for r in keyed)} all carry key {key!r}; keep one.")
    if keyed:
        return int(keyed[0]["id"])
    titled = [row for row in rows if row.get("title") == title and not row.get("externalId")]
    if len(titled) > 1:
        ids = sorted(int(row["id"]) for row in titled)
        raise de.DocumensoError(f"Templates {ids} are all titled {title!r} and none has key {key!r}; run `adopt` on the one to keep.")
    if titled:
        template_id = int(titled[0]["id"])
        _set_key(template_id, key, token=token)
        return template_id
    return None


def adopt_template(name: str, template_id: int, *, token: str | None = None) -> None:
    "Stamp the standing key for a form or pack onto an existing template."
    token_value = token or de.api_token()
    key = _key_for(name)
    holder = find_template_by_key(key, token=token_value)
    if holder not in (None, template_id):
        raise de.DocumensoError(f"Key {key!r} is already held by template {holder}.")
    _set_key(template_id, key, token=token_value)


def create_template(form: str, *, token: str | None = None) -> int:
    "Upload the PDF as a new Documenso TEMPLATE and place every field."
    token_value = token or de.api_token()
    return _create_template_from_forms(load_form(form)[0]["template"], [form], form_key(form), token_value)


def create_pack_template(pack: str, *, token: str | None = None) -> int:
    "One TEMPLATE holding every form in ``PACKS[pack]`` as separate documents."
    title, forms = _pack(pack)
    return _create_template_from_forms(title, list(forms), pack_key(pack), token or de.api_token())


def _pack(pack: str) -> tuple[str, tuple[str, ...]]:
    if pack not in PACKS:
        raise de.DocumensoError(f"Unknown pack {pack!r}; expected one of {sorted(PACKS)}.")
    return PACKS[pack]


def _create_template_from_forms(title: str, forms: list[str], key: str, token_value: str) -> int:
    loaded = [load_form(form) for form in forms]
    created = de._api_v2_multipart(
        "/api/v2/envelope/create", token=token_value, payload={
            "title": title,
            "type": "TEMPLATE",
            "externalId": key,
            "meta": de.document_meta(),
        },
    )
    envelope_id = str(created.get("id") or "")
    if not envelope_id:
        raise de.DocumensoError("Documenso template create response is missing an id.")
    try:
        item_created = de._api_v2_multipart(
            "/api/v2/envelope/item/create-many",
            token=token_value,
            payload={"envelopeId": envelope_id},
            files=[(f"{manifest['template']}.pdf", pdf_bytes) for manifest, pdf_bytes in loaded],
        )
        items = [row for row in (item_created.get("data") or []) if isinstance(row, Mapping)]
        if len(items) != len(loaded):
            raise de.DocumensoError(f"Template item create returned {len(items)} item(s) for {len(loaded)} PDF(s).")
        items = sorted(items, key=lambda row: row.get("order", 0))
        recipient = loaded[0][0]["recipient"]
        recipient_created = de._api(
            "POST",
            "/api/v2/envelope/recipient/create-many",
            token=token_value,
            json_body={
                "envelopeId": envelope_id,
                "data": [
                    {
                        "name": recipient["placeholderName"],
                        "email": PLACEHOLDER_EMAIL,
                        "role": recipient["role"],
                    }
                ],
            },
        )
        recipients = [row for row in (recipient_created.get("data") or []) if isinstance(row, Mapping)]
        if not recipients:
            raise de.DocumensoError("Template recipient create returned no recipients.")
        data = [
            {
                "type": field["type"],
                "recipientId": recipients[0]["id"],
                "envelopeItemId": item["id"],
                "page": field["page"],
                "positionX": field["positionX"],
                "positionY": field["positionY"],
                "width": field["width"],
                "height": field["height"],
                "fieldMeta": field["fieldMeta"],
            }
            for item, (manifest, _pdf) in zip(items, loaded)
            for field in manifest["fields"]
        ]
        de._api(
            "POST",
            "/api/v2/envelope/field/create-many",
            token=token_value,
            json_body={"envelopeId": envelope_id, "data": data},
        )
    except Exception:
        _discard_partial(key, token_value)
        raise
    template_id = find_template_by_key(key, token=token_value)
    if template_id is None:
        raise de.DocumensoError(f"Template {title!r} was created but no template carries key {key!r}.")
    return template_id


def _discard_partial(key: str, token: str) -> None:
    try:
        template_id = find_template_by_key(key, token=token)
        if template_id is not None:
            de._api("DELETE", f"/api/v1/templates/{template_id}", token=token)
    except Exception as exc:
        print(f"documenso_form_templates: could not discard partial template {key!r}: {exc}", file=sys.stderr)


def ensure_template(form: str, *, token: str | None = None) -> int:
    "Template id for ``form``: reuse the standing template, else create it."
    token_value = token or de.api_token()
    title = load_form(form)[0]["template"]
    existing = _standing_template_id(form_key(form), title, token=token_value)
    return existing if existing is not None else create_template(form, token=token_value)


def ensure_pack_template(pack: str, *, token: str | None = None) -> int:
    "Template id for ``pack``: reuse the standing pack template, else create it."
    token_value = token or de.api_token()
    existing = _standing_template_id(pack_key(pack), _pack(pack)[0], token=token_value)
    return existing if existing is not None else create_pack_template(pack, token=token_value)


def _prefill_fields(template_id: int, manifest: Mapping[str, Any], values: Mapping[str, str], *, token: str) -> list[dict[str, Any]]:
    "Documenso ``prefillFields`` for ``values`` keyed by the source's field keys."
    by_key = {f["key"]: f for f in manifest["fields"]}
    unknown = sorted(set(values) - set(by_key))
    if unknown:
        raise de.DocumensoError(f"Unknown field key(s) for {manifest['template']!r}: {unknown}")
    template = de._api("GET", f"/api/v1/templates/{template_id}", token=token)
    ids_by_label = {(f.get("fieldMeta") or {}).get("label"): f["id"] for f in template.get("Field") or []}
    prefill = []
    for key, value in values.items():
        spec = by_key[key]
        if spec["type"] not in ("TEXT", "DROPDOWN"):
            raise de.DocumensoError(f"Field {key!r} is {spec['type']} and cannot be prefilled.")
        label = spec["fieldMeta"]["label"]
        if label not in ids_by_label:
            raise de.DocumensoError(f"Field {key!r} is not on Documenso template {template_id}; rebuild it.")
        prefill.append({"id": ids_by_label[label], "type": spec["type"].lower(), "label": label, "value": str(value)})
    return prefill


def instantiate(
    form: str,
    *,
    recipient_name: str,
    recipient_email: str,
    prefill: Mapping[str, str] | None = None,
    external_id: str = "",
    token: str | None = None,
    title: str = "",
) -> dict[str, Any]:
    "A DRAFT envelope from the form's standing template, for one client. ``title`` names the envelope"
    external_id = de.require_external_id(external_id)
    token_value = token or de.api_token()
    template_id = ensure_template(form, token=token_value)
    if not prefill:
        return de.use_template_as_draft(
            template_id,
            recipient_name=recipient_name,
            recipient_email=recipient_email,
            external_id=external_id,
            token=token_value,
            title=title,
        )
    body: dict[str, Any] = {
        "templateId": template_id,
        "recipients": [
            {
                "id": de._template_recipient_id(template_id, token=token_value),
                "email": recipient_email,
                "name": recipient_name,
            }
        ],
        "distributeDocument": False,
        "prefillFields": _prefill_fields(template_id, load_form(form)[0], prefill, token=token_value),
    }
    body["externalId"] = external_id
    if title.strip():
        body["title"] = title.strip()
    return de._api("POST", "/api/v2/template/use", token=token_value, json_body=body)


def shared_prefill(
    pack: str,
    *,
    first_name: str = "",
    surname: str = "",
    address: str = "",
    postcode: str = "",
    dob: str = "",
    phone: str = "",
    mobile: str = "",
) -> dict[str, dict[str, str]]:
    "One set of client facts, expanded to every box in the pack that asks for it."
    _, forms = _pack(pack)
    ncf: dict[str, str] = {
        key: value.strip()
        for key, value in (
            ("first_name", first_name),
            ("surname", surname),
            ("address", address),
            ("postcode", postcode),
            ("dob", dob),
            ("phone", phone),
            ("mobile", mobile),
        )
        if value and value.strip()
    }
    loa: dict[str, str] = {}
    if address and address.strip():
        line = address.strip()
        if postcode and postcode.strip() and postcode.replace(" ", "").lower() not in line.replace(" ", "").lower():
            line = f"{line}, {postcode.strip()}"
        loa["address"] = line
    result = {"new-client": ncf, "loa": loa}
    return {form: values for form, values in result.items() if form in forms and values}


def _merge_prefill(*sources: Mapping[str, Mapping[str, str]]) -> dict[str, dict[str, str]]:
    "Later sources win, field by field."
    merged: dict[str, dict[str, str]] = {}
    for source in sources:
        for form, values in source.items():
            merged.setdefault(form, {}).update(values)
    return merged


def _pack_prefill_fields(
    template_id: int,
    forms: tuple[str, ...],
    prefill: Mapping[str, Mapping[str, str]],
    *,
    token: str,
) -> list[dict[str, Any]]:
    "``prefillFields`` for a pack, ``prefill`` keyed ``{form: {field_key: value}}``."
    unknown_forms = sorted(set(prefill) - set(forms))
    if unknown_forms:
        raise de.DocumensoError(f"Prefill names form(s) not in this pack: {unknown_forms}")
    template = de._api("GET", f"/api/v1/templates/{template_id}", token=token)
    items = sorted(
        (row for row in template.get("envelopeItems") or [] if isinstance(row, Mapping)),
        key=lambda row: row.get("order", 0),
    )
    if len(items) != len(forms):
        raise de.DocumensoError(f"Template {template_id} has {len(items)} document(s); expected {len(forms)}. Rebuild it.")
    item_id_by_form = {form: items[index]["id"] for index, form in enumerate(forms)}
    prefill_rows: list[dict[str, Any]] = []
    for form, values in prefill.items():
        manifest = load_form(form)[0]
        by_key = {f["key"]: f for f in manifest["fields"]}
        unknown = sorted(set(values) - set(by_key))
        if unknown:
            raise de.DocumensoError(f"Unknown field key(s) for {manifest['template']!r}: {unknown}")
        ids_by_label = {
            (f.get("fieldMeta") or {}).get("label"): f["id"]
            for f in template.get("Field") or []
            if f.get("envelopeItemId") == item_id_by_form[form]
        }
        for key, value in values.items():
            spec = by_key[key]
            if spec["type"] not in ("TEXT", "DROPDOWN"):
                raise de.DocumensoError(f"Field {key!r} in {form!r} is {spec['type']} and cannot be prefilled.")
            label = spec["fieldMeta"]["label"]
            if label not in ids_by_label:
                raise de.DocumensoError(f"Field {key!r} is not on {form!r} in template {template_id}; rebuild it.")
            prefill_rows.append({"id": ids_by_label[label], "type": spec["type"].lower(), "label": label, "value": str(value)})
    return prefill_rows


def instantiate_pack(
    pack: str,
    *,
    recipient_name: str,
    recipient_email: str,
    shared: Mapping[str, str] | None = None,
    prefill: Mapping[str, Mapping[str, str]] | None = None,
    external_id: str = "",
    token: str | None = None,
) -> dict[str, Any]:
    "A DRAFT envelope from the pack's standing template, one signing link for the lot."
    external_id = de.require_external_id(external_id)
    token_value = token or de.api_token()
    template_id = ensure_pack_template(pack, token=token_value)
    prefill = _merge_prefill(shared_prefill(pack, **dict(shared or {})), prefill or {})
    if not prefill:
        return de.use_template_as_draft(
            template_id,
            recipient_name=recipient_name,
            recipient_email=recipient_email,
            external_id=external_id,
            token=token_value,
        )
    body: dict[str, Any] = {
        "templateId": template_id,
        "recipients": [
            {
                "id": de._template_recipient_id(template_id, token=token_value),
                "email": recipient_email,
                "name": recipient_name,
            }
        ],
        "distributeDocument": False,
        "prefillFields": _pack_prefill_fields(template_id, _pack(pack)[1], prefill, token=token_value),
    }
    body["externalId"] = external_id
    return de._api("POST", "/api/v2/template/use", token=token_value, json_body=body)


def send(envelope: Mapping[str, Any], *, token: str | None = None) -> str:
    "Distribute a draft from ``instantiate`` and return the client's signing URL."
    token_value = token or de.api_token()
    envelope_id = str(envelope.get("envelopeId") or "")
    recipients = [row for row in (envelope.get("recipients") or []) if isinstance(row, Mapping)]
    if not envelope_id or not recipients:
        raise de.DocumensoError("Draft envelope is missing an envelopeId or recipient.")
    distributed = de._api(
        "POST",
        "/api/v2/envelope/distribute",
        token=token_value,
        json_body={"envelopeId": envelope_id, "meta": de.document_meta()},
    )
    de.verify_no_signing_email(envelope_id, token=token_value)
    for row in distributed.get("recipients") or []:
        if isinstance(row, Mapping) and row.get("id") == recipients[0].get("id") and row.get("signingUrl"):
            return str(row["signingUrl"])
    raise de.DocumensoError(f"Distribute response for envelope {envelope_id} has no signingUrl.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="List the templates in Documenso")
    ensure = sub.add_parser("ensure", help="Create any missing standing templates")
    ensure.add_argument("forms", nargs="+", choices=sorted(FORMS))
    ensure_pack = sub.add_parser("ensure-pack", help="Create any missing combined pack templates")
    ensure_pack.add_argument("packs", nargs="+", choices=sorted(PACKS))
    adopt = sub.add_parser("adopt", help="Stamp a form's or pack's standing key onto an existing template")
    adopt.add_argument("name", choices=sorted(FORMS) + sorted(PACKS))
    adopt.add_argument("template_id", type=int)
    args = parser.parse_args(argv)
    if args.command == "list":
        for row in list_templates():
            print(row.get("id"), row.get("externalId") or "-", row.get("title"), sep="\t")
    elif args.command == "adopt":
        adopt_template(args.name, args.template_id)
        print(f"{args.name}: key {_key_for(args.name)} now on template {args.template_id}")
    elif args.command == "ensure-pack":
        for pack in args.packs:
            print(f"{pack}: template id {ensure_pack_template(pack)}")
    else:
        for form in args.forms:
            print(f"{form}: template id {ensure_template(form)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
