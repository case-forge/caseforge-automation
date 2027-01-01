#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish_rescue as pr
import publish_worker as pw

FOLDER = Path(__file__).resolve().parent / "error-pages"


def hosts(conf: dict, hostnames) -> tuple[list[str], list[str]]:
    missing = [k for k in (*conf["staff"], *conf["clients"]) if not hostnames.get(k)]
    if missing:
        raise pw.ManifestError(f"the firm profile has no hostname for: {', '.join(missing)}")
    return [hostnames[k] for k in conf["staff"]], [hostnames[k] for k in conf["clients"]]


def main(argv: list[str]) -> int:
    from firm_profile import load_profile

    conf, firm = json.loads((FOLDER / "worker.json").read_text(encoding="utf-8")), load_profile()
    staff, clients = hosts(conf, firm.hostnames)
    cf = pr.Cloudflare(pw.credentials(pw.vault_name(argv)))
    account = pw.account_id(cf.headers, staff[0])
    zone = cf("GET", f"/zones?name={'.'.join(staff[0].split('.')[-2:])}")[0]["id"]
    mine = {r["pattern"]: r["id"] for r in cf("GET", f"/zones/{zone}/workers/routes") or [] if r.get("script") == conf["worker"]}
    want = [f"{h}/*" for h in (*staff, *clients)]
    if "--plan" in argv:
        print("in front now: " + (", ".join(sorted(mine)) or "nothing"))
        print("would be: " + ", ".join(want))
        return 0
    if "--remove" in argv:
        for ident in mine.values():
            cf("DELETE", f"/zones/{zone}/workers/routes/{ident}")
        print(f"removed from {len(mine)} site(s)")
        return 0
    rescue = firm.hostnames.get("rescue", "")
    bindings = [{"type": "plain_text", "name": "STAFF_HOSTS", "text": ",".join(staff)},
                {"type": "plain_text", "name": "RESCUE_URL", "text": f"https://{rescue}/" if rescue else ""}]
    body, boundary = pr.upload_body({"worker.js": (FOLDER / "worker.js").read_text(encoding="utf-8")}, conf["compatibility_date"], bindings)
    script = f"/accounts/{account}/workers/scripts/{conf['worker']}"
    cf("PUT", script, body, f"multipart/form-data; boundary={boundary}")
    cf("POST", f"{script}/subdomain", {"enabled": False, "previews_enabled": False})
    for pattern in want:
        route = {"pattern": pattern, "script": conf["worker"], "request_limit_fail_open": True}
        if pattern in mine:
            cf("PUT", f"/zones/{zone}/workers/routes/{mine[pattern]}", route)
        else:
            cf("POST", f"/zones/{zone}/workers/routes", route)
    print(f"in front of {len(want)} site(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
