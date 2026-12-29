#!/usr/bin/env python3
"Check the send gate's arm key and Graph credentials after a rotation, without arming or sending anything."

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

CLASS_NAME = "key-check"
MEANING = {
    401: "arm key rejected: the Function does not hold this value (restart it, or the value differs)",
    404: "arm key accepted and Graph reached: the gate looked for the message and found it gone",
    422: "arm key accepted and Graph reached: the gate refused the class, as it should",
}


def sign(key: bytes, timestamp: str, body: bytes) -> str:
    return hmac.new(key, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def build_request(url: str, draft_id: str, key: bytes, now: float | None = None) -> urllib.request.Request:
    body = json.dumps({"draft_id": draft_id, "draft_class": CLASS_NAME, "expected_recipients": []}).encode()
    timestamp = str(int(now if now is not None else time.time()))
    return urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Gate-Timestamp": timestamp,
        "X-Gate-Signature": sign(key, timestamp, body), "User-Agent": "CaseForge-gate-key-check/1.0"})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="the Function's full /api/arm address")
    parser.add_argument("--draft-id", required=True, help="the id of a message that has already been sent")
    args = parser.parse_args(argv)
    key = getpass.getpass("Arm key (hidden): ").strip().encode()
    if not key:
        print("No key entered.")
        return 2
    try:
        with urllib.request.urlopen(build_request(args.url, args.draft_id, key), timeout=60) as response:
            code = response.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except urllib.error.URLError as exc:
        print(f"Could not reach the Function: {exc.reason}")
        return 2
    print(f"HTTP {code}: " + MEANING.get(code, "unexpected: 5xx means Graph or storage failed; 202 would mean it ARMED (it must not)"))
    return 0 if code in (404, 422) else 1


if __name__ == "__main__":
    sys.exit(main())
