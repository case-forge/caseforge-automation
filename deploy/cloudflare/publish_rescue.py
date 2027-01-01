#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish_worker as pw

FOLDER = Path(__file__).resolve().parent / "rescue"
MODULES = ("worker.js", "logic.js", "page.js", "map.js", "icons.js")
HUB_UNIT = pw.REPO_ROOT / "deploy" / "systemd" / "ndichie-hub-api.service"
BEAT_PATH = "/api/beat"
PUBLIC_SERVICES = {
    "microsoft": "https://login.microsoftonline.com/common/v2.0/.well-known/openid-configuration",
    "outlook": "https://graph.microsoft.com/v1.0/",
    "ai": "https://openrouter.ai/api/v1/models",
    "invites": "https://api.resend.com/",
}

SITES = (("crm", "CRM"), ("sign", "Document signing"), ("export_board", "referrer's status board"))


def people(unit_text: str) -> tuple[str, str]:
    out = []
    for name in ("CASEFORGE_CHAT_ADMIN_USERS", "CASEFORGE_DEV_USERS"):
        found = re.findall(rf"^Environment={name}=(\S+)$", unit_text, re.M)
        if len(found) != 1:
            raise pw.ManifestError(f"{HUB_UNIT.name}: expected one {name}")
        out.append(found[0])
    return out[0], out[1]


def upload_body(modules: dict[str, str], date: str, bindings: list[dict]) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    meta = json.dumps({"main_module": MODULES[0], "compatibility_date": date, "bindings": bindings})
    parts = [("metadata", "", "application/json", meta)] + [(n, f'; filename="{n}"', "application/javascript+module", t) for n, t in modules.items()]
    body = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{n}"{f}\r\nContent-Type: {c}\r\n\r\n{t}\r\n' for n, f, c, t in parts)
    return (body + f"--{boundary}--\r\n").encode(), boundary


class Cloudflare:
    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = headers

    def __call__(self, method: str, path: str, body=None, content_type: str = "application/json"):
        data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        req = urllib.request.Request(pw.API + path, data=data, method=method, headers={**self.headers, "Content-Type": content_type})
        try:
            answer = json.load(urllib.request.urlopen(req, timeout=60))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{method} {path.split('?')[0].split('/', 3)[-1]}: HTTP {exc.code} {exc.read()[:300].decode(errors='replace')}") from exc
        return answer.get("result")


def access_app(cf, account: str, want: dict, policy: dict) -> str:
    for app in cf("GET", f"/accounts/{account}/access/apps") or []:
        if app.get("domain") == want["domain"]:
            return app["aud"]
    app = cf("POST", f"/accounts/{account}/access/apps", {"type": "self_hosted", **want})
    cf("POST", f"/accounts/{account}/access/apps/{app['id']}/policies", policy)
    return app["aud"]


def viewers(cf, account: str, domain: str) -> list[dict]:
    app = next(a for a in cf("GET", f"/accounts/{account}/access/apps") if a.get("domain") == domain)
    allow = [p for p in cf("GET", f"/accounts/{account}/access/apps/{app['id']}/policies") if p["decision"] == "allow"]
    out = [rule for p in allow for rule in p["include"]]
    if not out or any(set(rule) != {"email"} for rule in out):
        raise pw.ManifestError(f"{domain}: its sign-in is not a plain list of addresses, so it was not copied")
    return out


def secret(vault: str, name: str) -> str:
    value = subprocess.run(["az", "keyvault", "secret", "show", "--vault-name", vault, "--name", name, "--query", "value", "-o", "tsv"],
                           check=True, capture_output=True, text=True).stdout.strip()
    if not value:
        raise RuntimeError(f"{name} is empty")
    return value


def production_vault() -> str:
    import firm_profile

    return firm_profile._load_unpinned_profile().key_vault_name


def outside(hostnames) -> dict[str, str]:
    azure = pw.REPO_ROOT / "deploy" / "azure"
    apps = {k: json.loads((azure / folder / "deploy.json").read_text(encoding="utf-8")) for k, folder in (("sending", "mail-send-gate"), ("watcher", "canary"))}
    return {**PUBLIC_SERVICES, **{k: f"https://{a['app']}.azurewebsites.net{a['probe']['path']}" for k, a in apps.items()},
            "keys": f"https://{production_vault()}.vault.azure.net/secrets?api-version=7.4", "front": f"https://{hostnames['amend']}/"}


def refuses_strangers(host: str) -> list[str]:
    class Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_a):
            return None

    problems, opener = [], urllib.request.build_opener(Stay)
    for path, data, expected in (("/", None, (302, 401, 403)), ("/api/action", b"{}", (302, 401, 403)), (BEAT_PATH, b"{}", (401,))):
        req = urllib.request.Request(f"https://{host}{path}", data=data, headers={"User-Agent": pw.USER_AGENT})
        try:
            status = opener.open(req, timeout=20).status
        except urllib.error.HTTPError as exc:
            status = exc.code
        except urllib.error.URLError as exc:
            status = str(exc.reason)
        if status not in expected:
            problems.append(f"{path}: answered {status}, expected one of {expected}")
    return problems


def main(argv: list[str]) -> int:
    conf = json.loads((FOLDER / "worker.json").read_text(encoding="utf-8"))
    admins, devs = people(HUB_UNIT.read_text(encoding="utf-8"))
    from firm_profile import load_profile

    firm, vault = load_profile(), pw.vault_name(argv)
    host = firm.hostnames.get("rescue", "")
    if not (host and firm.hosting_panel_url and firm.signing.notify_from):
        raise pw.ManifestError("the firm profile needs hostnames.rescue, hosting_panel_url and signing.notify_from")
    cf = Cloudflare(pw.credentials(vault))
    account = pw.account_id(cf.headers, host)
    allowed = viewers(cf, account, firm.hostnames["crm"])
    databases = {d["name"]: d["uuid"] for d in cf("GET", f"/accounts/{account}/d1/database") or []}
    if "--plan" in argv:
        apps = {a.get("domain") for a in cf("GET", f"/accounts/{account}/access/apps") or []}
        print(f"address {host}; {len(allowed)} people may look, {len(admins.split(','))} may restart, {len(devs.split(','))} get the emails")
        print(f"database: {'exists' if conf['database'] in databases else 'to create'}; sign-in: {'exists' if host in apps else 'to create'}")
        return 0
    secrets = {"BEAT_KEY": secret(vault, "rescue-beat-key"), "RESEND_KEY": secret(production_vault(), "resend-api-key")}
    database = databases.get(conf["database"]) or cf("POST", f"/accounts/{account}/d1/database", {"name": conf["database"]})["uuid"]
    cf("POST", f"/accounts/{account}/d1/database/{database}/query", {"sql": conf["schema"]})
    audience = access_app(cf, account, {"name": f"{firm.firm_initials} Rescue", "domain": host, "session_duration": "24h"},
                          {"name": f"{firm.firm_initials} staff (email OTP)", "decision": "allow", "include": allowed, "precedence": 1})
    access_app(cf, account, {"name": f"{firm.firm_initials} Rescue server reports", "domain": host + BEAT_PATH, "session_duration": "24h"},
               {"name": "Signed reports", "decision": "bypass", "include": [{"everyone": {}}], "precedence": 1})
    name = firm.firm_initials
    text = {"HOST": host, "ACCESS_TEAM": firm.access_team_domain, "ACCESS_AUD": audience, "ADMINS": admins, "DEVS": devs, "ALERT_TO": devs,
            "ALERT_FROM": f"{name} rescue <{firm.signing.notify_from}>", "FIRM": name, "PANEL_URL": firm.hosting_panel_url, "PANEL_NAME": firm.hosting_panel_name,
            "OUTSIDE": json.dumps(outside(firm.hostnames)), "LINKS": json.dumps([[label, f"https://{firm.hostnames[k]}/"] for k, label in SITES if firm.hostnames.get(k)])}
    bindings = [{"type": "d1", "name": "DB", "id": database}, *({"type": "plain_text", "name": k, "text": v} for k, v in text.items()),
                *({"type": "secret_text", "name": k, "text": v} for k, v in secrets.items())]
    body, boundary = upload_body({n: (FOLDER / n).read_text(encoding="utf-8") for n in MODULES}, conf["compatibility_date"], bindings)
    script = f"/accounts/{account}/workers/scripts/{conf['worker']}"
    cf("PUT", script, body, f"multipart/form-data; boundary={boundary}")
    cf("POST", f"{script}/subdomain", {"enabled": False, "previews_enabled": False})
    cf("PUT", f"{script}/schedules", [{"cron": "* * * * *"}])
    zone = cf("GET", f"/zones?name={'.'.join(host.split('.')[-2:])}")[0]["id"]
    cf("PUT", f"/accounts/{account}/workers/domains", {"hostname": host, "service": conf["worker"], "zone_id": zone, "environment": "production"})
    problems = refuses_strangers(host)
    print("\n".join(problems) or f"published: https://{host}/")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
