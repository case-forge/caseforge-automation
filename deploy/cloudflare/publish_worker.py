#!/usr/bin/env python3
"Publish a static-file Cloudflare Worker from a folder."
from __future__ import annotations

import base64
import json
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tools"))
MAX_SCRIPT_BYTES = 900_000
KEY_SECRET, EMAIL_SECRET = "cloudflare-global-api-key", "cloudflare-api-email"
API = "https://api.cloudflare.com/client/v4"
USER_AGENT = "CaseForge-deploy-check/1.0"


class ManifestError(ValueError):
    pass


def load_manifest(directory: Path) -> dict:
    path = Path(directory) / "worker.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManifestError(f"{path}: cannot read ({exc})") from exc
    for key in ("worker", "compatibility_date", "assets"):
        if key not in manifest:
            raise ManifestError(f"{path}: missing {key}")
    if not manifest["assets"]:
        raise ManifestError(f"{path}: no assets")
    for asset in manifest["assets"]:
        if not {"file", "type", "url_file"} <= set(asset):
            raise ManifestError(f"{path}: every asset needs file, type and url_file")
    return manifest


def read_url(root: Path, url_file: str) -> urllib.parse.ParseResult:
    url = (root / url_file).read_text(encoding="utf-8").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or len(parsed.path) < 8:
        raise ManifestError(f"{url_file}: needs an https address with a secret path")
    return parsed


def resolve_assets(manifest: dict, root: Path = REPO_ROOT) -> list[dict]:
    "Each asset with its bytes, public host and secret path. All assets must share one host."
    out = []
    for asset in manifest["assets"]:
        parsed = read_url(root, asset["url_file"])
        data = (root / asset["file"]).read_bytes()
        out.append({"path": parsed.path, "host": parsed.hostname, "type": asset["type"], "bytes": data})
    if len({a["host"] for a in out}) != 1 or len({a["path"] for a in out}) != len(out):
        raise ManifestError("assets must share one host and each need its own path")
    return out


def worker_source(assets: list[dict]) -> str:
    table = ",\n".join(
        f'  {json.dumps(a["path"])}: {{type: {json.dumps(a["type"])}, b64: {json.dumps(base64.b64encode(a["bytes"]).decode())}}}'
        for a in assets
    )
    source = f"""const ASSETS = {{
{table}
}};
const cache = {{}};
const SAFE = {{"x-content-type-options":"nosniff","content-security-policy":"default-src 'none'"}};
export default {{
  async fetch(req) {{
    const u = new URL(req.url);
    const a = ASSETS[u.pathname];
    if (!a || !["GET","HEAD"].includes(req.method))
      return new Response("Not found", {{status:404, headers:{{"content-type":"text/plain","x-content-type-options":"nosniff","cache-control":"no-store"}}}});
    cache[u.pathname] ??= Uint8Array.from(atob(a.b64), c => c.charCodeAt(0));
    const bytes = cache[u.pathname];
    return new Response(req.method==="HEAD"?null:bytes, {{headers:{{...SAFE,"content-type":a.type,"cache-control":"public, max-age=300","content-length":String(bytes.length)}}}});
  }}
}};
"""
    if len(source.encode()) > MAX_SCRIPT_BYTES:
        raise ManifestError("the assets are too large for one Worker script")
    return source


def multipart(source: str, compatibility_date: str) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    meta = json.dumps({"main_module": "worker.js", "compatibility_date": compatibility_date})
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="metadata"\r\nContent-Type: application/json\r\n\r\n{meta}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="worker.js"; filename="worker.js"\r\n'
            f'Content-Type: application/javascript+module\r\n\r\n{source}\r\n--{boundary}--\r\n').encode()
    return body, boundary


def vault_name(argv: list[str]) -> str:
    "``--vault NAME`` if given, else the box's management vault (the Cloudflare key is kept there), else its own."
    if "--vault" in argv and argv.index("--vault") + 1 < len(argv):
        return argv[argv.index("--vault") + 1]
    from firm_profile import load_profile, management_vault_name

    return management_vault_name() or load_profile().key_vault_name


def credentials(vault: str) -> dict[str, str]:
    def secret(name: str) -> str:
        return subprocess.run(["az", "keyvault", "secret", "show", "--vault-name", vault, "--name", name, "--query", "value",
                               "-o", "tsv"], check=True, capture_output=True, text=True).stdout.strip()
    return {"X-Auth-Email": secret(EMAIL_SECRET), "X-Auth-Key": secret(KEY_SECRET)}


def account_id(headers: dict[str, str], host: str) -> str:
    zone = ".".join(host.split(".")[-2:])
    request = urllib.request.Request(f"{API}/zones?name={zone}", headers=headers)
    result = json.load(urllib.request.urlopen(request, timeout=30))["result"]
    if not result:
        raise ManifestError(f"no Cloudflare zone for {zone}")
    return result[0]["account"]["id"]


def upload(headers: dict[str, str], account: str, worker: str, source: str, compatibility_date: str) -> None:
    body, boundary = multipart(source, compatibility_date)
    request = urllib.request.Request(f"{API}/accounts/{account}/workers/scripts/{worker}", data=body, method="PUT",
                                     headers={**headers, "Content-Type": f"multipart/form-data; boundary={boundary}"})
    result = json.load(urllib.request.urlopen(request, timeout=60))
    if not result.get("success"):
        raise RuntimeError(f"upload refused: {result.get('errors')}")


def _get(url: str) -> urllib.request.Request:
    return urllib.request.Request(url, headers={"User-Agent": USER_AGENT})


def verify(assets: list[dict]) -> list[str]:
    "Problems found fetching each public address and one wrong path; an empty list means it all checks out."
    problems = []
    host = assets[0]["host"]
    for a in assets:
        try:
            with urllib.request.urlopen(_get(f"https://{host}{a['path']}"), timeout=30) as response:
                got, kind = len(response.read()), response.headers.get("content-type", "")
        except urllib.error.URLError as exc:
            problems.append(f"{a['path'][:6]}…: {exc}")
            continue
        if got != len(a["bytes"]) or kind != a["type"]:
            problems.append(f"{a['path'][:6]}…: served {got} bytes as {kind}, expected {len(a['bytes'])} as {a['type']}")
    try:
        urllib.request.urlopen(_get(f"https://{host}/not-an-asset.jpg"), timeout=30)
        problems.append("a wrong path did not return 404")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            problems.append(f"a wrong path returned {exc.code}, expected 404")
    return problems


def main(argv: list[str]) -> int:
    args = [a for i, a in enumerate(argv) if not a.startswith("--") and not (i and argv[i - 1] == "--vault")]
    if len(args) != 1:
        print(__doc__)
        return 2
    try:
        manifest = load_manifest(Path(args[0]))
        assets = resolve_assets(manifest)
        source = worker_source(assets)
    except (ManifestError, OSError) as exc:
        print(f"bad manifest: {exc}")
        return 2
    if "--check" not in argv:
        headers = credentials(vault_name(argv))
        upload(headers, account_id(headers, assets[0]["host"]), manifest["worker"], source, manifest["compatibility_date"])
        print(f"uploaded {manifest['worker']} with {len(assets)} assets")
    problems = verify(assets)
    for line in problems:
        print("PROBLEM:", line)
    print("every asset verified" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
