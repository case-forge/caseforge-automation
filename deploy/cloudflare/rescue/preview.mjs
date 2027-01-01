
import { randomBytes } from "node:crypto";
import http from "node:http";
import { ACTIONS, SERVICES, assess, refusal } from "./logic.js";
import { render } from "./page.js";

const SHOW = { up: [], "reports stopped": undefined, crm: ["crm"], many: ["crm", "signing", "database"], keys: ["keys"], microsoft: ["microsoft", "outlook", "keys"], connection: ["connection"], server: null, running: ["crm"] };
http.createServer((req, res) => {
  const url = new URL(req.url, "http://preview");
  if (req.method === "POST") { res.writeHead(200, { "content-type": "application/json" }); return res.end(JSON.stringify({ message: "This is a preview, so nothing was done." })); }
  const show = Object.hasOwn(SHOW, url.searchParams.get("show") ?? "") ? url.searchParams.get("show") : "up";
  const now = Date.now(), down = SHOW[show], isAdmin = !url.searchParams.has("staff"), nonce = randomBytes(16).toString("base64");
  const state = assess({ at: down ? now - 20_000 : now - 9 * 60_000, services: Object.fromEntries(SERVICES.map((s) => [s.id, { ok: !down?.includes(s.id) }])) }, now,
    { at: now - 20_000, services: Object.fromEntries([...SERVICES.map((s) => s.id), "front"].map((id) => [id, { ok: !(down ?? []).includes(id) && !(id === "front" && down === null) }])) });
  const pending = show === "running" ? { action: "restart-crm", at: now - 40_000 } : null;
  const blocked = {};
  for (const a of Object.keys(ACTIONS)) { const why = refusal(a, { state, pending, lastServerRestart: 0, now, isAdmin }); if (why) blocked[a] = why; }
  const answer = url.searchParams.has("answer") || show === "crm" ? { at: now - 600_000, text: "**Cause**\n\nThe morning scan ran at 04:35, while the client database was restarting, so it found no cases and still reported success.\n\n**Fixed or not**\n\nNot fixed, and nothing was restarted. The database is working again.\n\n**What to do next**\n\nNothing today. If the board is still empty tomorrow, press Restart the CRM.\n\n**Evidence**\n\n`sync_scan.py` line 452 treats a failed read as an empty list." } : null;
  const links = [["CRM", "#"], ["Document signing", "#"], ["referrer's status board", "#"]];
  const log = [{ at: now - 86_400_000, text: "The CRM came back" }, { at: now - 86_520_000, text: "solicitor@example.test pressed Restart the CRM" }];
  const bar = `<nav class="muted" style="text-align:center;padding:.6rem">Preview: ${Object.keys(SHOW).map((k) => `<a href="/?show=${k}">${k}</a>`).join(" · ")} · <a href="/?show=crm&amp;staff=1">crm, not an admin</a></nav>`;
  res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
  res.end(render({ state, isAdmin, email: "solicitor@example.test", pending, blocked, log, now, nonce, contact: "", answer, links }).replace("<body>", `<body>${bar}`));
}).listen(Number(process.argv[3]), process.argv[2]);
