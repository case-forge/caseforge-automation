from __future__ import annotations

import argparse
import base64
import email
from email import policy
import html
import re
import sys
from pathlib import Path
from urllib.parse import unquote

_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import firm_profile

DEFAULT_HEADING = firm_profile.load_profile().email_heading


def parse_md_email(path: Path) -> dict[str, object]:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    metadata: dict[str, str] = {}
    body_start = 0
    for i, line in enumerate(lines):
        if not line.strip():
            body_start = i + 1
            break
        if ":" in line:
            key, value = line.split(":", 1)
            metadata[key.strip().upper()] = value.strip()
    body = "\n".join(lines[body_start:]).lstrip()
    if body.startswith("[BODY]"):
        body = body[len("[BODY]") :].lstrip()

    return {
        "from": metadata.get("FROM", ""),
        "to": metadata.get("TO", ""),
        "cc": metadata.get("CC", ""),
        "bcc": metadata.get("BCC", ""),
        "subject": metadata.get("SUBJECT", ""),
        "sent": metadata.get("SENT", ""),
        "received": metadata.get("RECEIVED", ""),
        "attachments": [],
        "body": body,
        "body_is_html": False,
    }


def _part_text(part: email.message.EmailMessage) -> str:
    try:
        return part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        charset = part.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace")


def _normalise_cid(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    text = re.sub(r"^cid:", "", text, flags=re.IGNORECASE)
    text = unquote(text).strip().strip("<>\"' ")
    return text.lower()


def _inline_data_uri(part: email.message.EmailMessage) -> str:
    payload = part.get_payload(decode=True) or b""
    if not payload:
        return ""
    content_type = str(part.get_content_type() or "application/octet-stream").strip()
    encoded = base64.b64encode(payload).decode("ascii")
    return f"data:{content_type};base64,{encoded}"


def _resolve_inline_cids(raw_html: str, inline_parts: list[dict[str, str]]) -> str:
    cid_map: dict[str, str] = {}
    for item in inline_parts:
        data_uri = str(item.get("data_uri", "")).strip()
        if not data_uri:
            continue
        for key in (
            _normalise_cid(str(item.get("content_id", ""))),
            _normalise_cid(str(item.get("name", ""))),
        ):
            if key and key not in cid_map:
                cid_map[key] = data_uri

    if not cid_map:
        return raw_html

    def repl(match: re.Match[str]) -> str:
        key = _normalise_cid(match.group(1))
        return cid_map.get(key, match.group(0))

    return re.sub(r'cid:([^\'"\s>]+)', repl, raw_html, flags=re.IGNORECASE)


def _body_and_inline_parts(message: email.message.EmailMessage) -> tuple[str, bool]:
    if not message.is_multipart():
        content_type = message.get_content_type()
        body = _part_text(message)
        return body, content_type == "text/html"

    plain_text = ""
    html_text = ""
    inline_parts: list[dict[str, str]] = []

    for part in message.walk():
        disposition = part.get_content_disposition()
        content_type = part.get_content_type()
        maintype = part.get_content_maintype()

        if disposition == "attachment":
            continue

        if content_type == "text/plain" and not plain_text:
            plain_text = _part_text(part)
            continue

        if content_type == "text/html" and not html_text:
            html_text = _part_text(part)
            continue

        if maintype == "image":
            content_id = str(part.get("Content-ID", "")).strip()
            data_uri = _inline_data_uri(part)
            if data_uri and (disposition == "inline" or content_id):
                inline_parts.append(
                    {
                        "content_id": content_id,
                        "name": str(part.get_filename() or "").strip(),
                        "data_uri": data_uri,
                    }
                )

    if html_text:
        return _resolve_inline_cids(html_text, inline_parts), True
    return plain_text, False


def parse_eml_email(path: Path) -> dict[str, object]:
    with path.open("rb") as fh:
        message = email.message_from_binary_file(fh, policy=policy.default)

    attachments: list[str] = []
    for part in message.walk():
        if part.get_content_disposition() == "attachment":
            filename = part.get_filename()
            if filename:
                attachments.append(filename)

    sent = str(message.get("Date", "")).strip()
    body, body_is_html = _body_and_inline_parts(message)
    return {
        "from": str(message.get("From", "")).strip(),
        "to": str(message.get("To", "")).strip(),
        "cc": str(message.get("Cc", "")).strip(),
        "bcc": str(message.get("Bcc", "")).strip(),
        "subject": str(message.get("Subject", "")).strip(),
        "sent": sent,
        "received": "",
        "attachments": attachments,
        "body": body.strip(),
        "body_is_html": body_is_html,
    }


def normalise_blank(value: str) -> str:
    return value if value.strip() else ""


def metadata_rows(payload: dict[str, object]) -> str:
    rows: list[tuple[str, str]] = [
        ("From", normalise_blank(str(payload["from"]))),
        ("Sent", normalise_blank(str(payload["sent"]))),
        ("Received", normalise_blank(str(payload["received"]))),
        ("To", normalise_blank(str(payload["to"]))),
        ("Cc", normalise_blank(str(payload["cc"]))),
        ("Bcc", normalise_blank(str(payload["bcc"]))),
        ("Subject", normalise_blank(str(payload["subject"]))),
    ]
    attachments = [item for item in payload.get("attachments", []) if str(item).strip()]
    if attachments:
        rows.append(("Attachments", "; ".join(str(item) for item in attachments)))

    row_html: list[str] = []
    for label, value in rows:
        if value == "" and label in {"Cc", "Bcc", "Received"}:
            if label != "Received":
                continue
        row_html.append(
            f"<div class='meta-row'><span class='meta-label'>{html.escape(label)}:</span> "
            f"<span class='meta-value'>{html.escape(value)}</span></div>"
        )
    return "\n".join(row_html)


def body_html(body: str) -> str:
    escaped = html.escape(body).replace("\r\n", "\n").replace("\r", "\n")
    return escaped.replace("\n", "<br>\n")


def rendered_body(payload: dict[str, object]) -> str:
    body = str(payload["body"])
    if bool(payload.get("body_is_html")):
        return body
    return body_html(body)


def build_html(payload: dict[str, object], heading: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{html.escape(str(payload["subject"]) or "Email Print")}</title>
<style>
body {{
    font-family: Calibri, Arial, sans-serif;
    font-size: 11pt;
    line-height: 1.25;
    color: #000;
    margin: 22mm 18mm;
}}
.heading {{
    font-size: 13pt;
    font-weight: 600;
    margin-bottom: 8px;
}}
.meta-block {{
    margin-bottom: 14px;
}}
.meta-row {{
    margin: 0 0 2px 0;
}}
.meta-label {{
    font-weight: 700;
}}
.body {{
    white-space: normal;
}}
img {{
    max-width: 100%;
    height: auto;
}}
</style>
</head>
<body>
<div class="heading">{html.escape(heading)}</div>
<div class="meta-block">
{metadata_rows(payload)}
</div>
<div class="body">{rendered_body(payload)}</div>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output-html", required=True)
    parser.add_argument("--heading", default=DEFAULT_HEADING)
    args = parser.parse_args()

    src = Path(args.input)
    out = Path(args.output_html)
    out.parent.mkdir(parents=True, exist_ok=True)

    suffix = src.suffix.lower()
    if suffix == ".md":
        payload = parse_md_email(src)
    elif suffix == ".eml":
        payload = parse_eml_email(src)
    else:
        raise SystemExit(f"Unsupported input type: {src}")

    out.write_text(build_html(payload, args.heading), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
