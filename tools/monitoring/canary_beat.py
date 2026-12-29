#!/usr/bin/env python3
"canary_beat.py -- send one signed check-in to the canary Azure Function (deploy/azure/canary)."
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.request

TIMEOUT_SECONDS = 15


def build_request(url: str, source: str, key: bytes, note: str = "", deploy: bool = False, now: float | None = None) -> urllib.request.Request:
    "The signed POST. Signature is hex HMAC-SHA256 over ``timestamp.body``, as the Function checks it."
    payload: dict[str, object] = {"source": source}
    if note:
        payload["note"] = note[:80]
    if deploy:
        payload["deploy"] = True
    body = json.dumps(payload, separators=(",", ":")).encode()
    stamp = str(int(time.time() if now is None else now))
    sig = hmac.new(key, stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Canary-Timestamp", stamp)
    req.add_header("X-Canary-Signature", sig)
    return req


def main(argv: list[str] | None = None, environ: dict[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--note", default="")
    parser.add_argument("--deploy", action="store_true", help="flag this beat as a deploy, opening the source's grace window")
    parser.add_argument("--key-env", default="CANARY_KEY")
    parser.add_argument("--dry-run", action="store_true", help="build the request and print its URL and source only")
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    url, source, key = env.get("CANARY_BEAT_URL", ""), env.get("CANARY_BEAT_SOURCE", ""), env.get(args.key_env, "")
    if not (url and source and key):
        print(f"canary_beat: CANARY_BEAT_URL, CANARY_BEAT_SOURCE and {args.key_env} must all be set", file=sys.stderr)
        return 2
    req = build_request(url, source, key.encode(), args.note, args.deploy)
    if args.dry_run:
        print(f"would beat {source}")
        return 0
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            return 0 if resp.status == 200 else 1
    except urllib.error.HTTPError as exc:
        print(f"canary_beat: HTTP {exc.code}", file=sys.stderr)
    except Exception as exc:
        print(f"canary_beat: failed ({type(exc).__name__})", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
