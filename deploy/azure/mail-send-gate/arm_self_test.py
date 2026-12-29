#!/usr/bin/env python3
"Arm ONE self-test draft by hand, to prove the whole send path after a rotation (owner-run, hidden key prompt)."

from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import json
import sys
import time
import urllib.error
import urllib.request

CLASS_NAME = "send-gate-self-test"
DELAY_MINUTES = 1


def sign(key: bytes, timestamp: str, body: bytes) -> str:
    return hmac.new(key, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def build_request(url: str, draft_id: str, to: str, key: bytes, now: float | None = None) -> urllib.request.Request:
    body = json.dumps({"draft_id": draft_id, "draft_class": CLASS_NAME, "expected_recipients": [to],
                       "delay_minutes": DELAY_MINUTES}).encode()
    timestamp = str(int(now if now is not None else time.time()))
    return urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Gate-Timestamp": timestamp,
        "X-Gate-Signature": sign(key, timestamp, body), "User-Agent": "CaseForge-gate-self-test/1.0"})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="the Function's full /api/arm address")
    parser.add_argument("--draft-id", required=True)
    parser.add_argument("--to", required=True, help="the test recipient (must be on the gate's test list)")
    args = parser.parse_args(argv)
    key = getpass.getpass("Arm key (hidden): ").strip().encode()
    if not key:
        print("No key entered.")
        return 2
    try:
        with urllib.request.urlopen(build_request(args.url, args.draft_id, args.to, key), timeout=90) as response:
            code, text = response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        code, text = exc.code, exc.read().decode()
    except urllib.error.URLError as exc:
        print(f"Could not reach the Function: {exc.reason}")
        return 2
    print(f"HTTP {code}: {text}")
    if code == 202:
        print("Armed. It should send in about a minute; look for the email with the AUTO-SENT category.")
    return 0 if code == 202 else 1


if __name__ == "__main__":
    sys.exit(main())
