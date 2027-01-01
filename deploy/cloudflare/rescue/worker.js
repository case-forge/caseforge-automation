
import { ACTIONS, ANSWER_KEPT_MS, COMMAND_EXPIRES_MS, alerts, assess, refusal } from "./logic.js";
import { render } from "./page.js";

const BEAT_SKEW_MS = 2 * 60_000, TAKEN_EXPIRES_MS = 10 * 60_000, DAY_MS = 86_400_000, MAX_BEAT_BYTES = 8_000;
const bytes = (s) => new TextEncoder().encode(s);
const list = (s) => new Set(String(s ?? "").split(",").map((x) => x.trim().toLowerCase()).filter(Boolean));
const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", "cache-control": "no-store" } });

export function store(db) {
  const run = (sql, ...args) => db.prepare(sql).bind(...args).run();
  return {
    async get(k) { const r = await db.prepare("SELECT v FROM kv WHERE k = ?").bind(k).first(); return r ? JSON.parse(r.v) : null; },
    put: (k, v) => run("INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT (k) DO UPDATE SET v = excluded.v", k, JSON.stringify(v)),

    async claim(k, v) { return (await run("INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT (k) DO NOTHING", k, JSON.stringify(v))).meta.changes === 1; },

    async swap(k, from, to) { return (await run("UPDATE kv SET v = ? WHERE k = ? AND v = ?", JSON.stringify(to), k, JSON.stringify(from))).meta.changes === 1; },
    async drop(k, was) { return (await run("DELETE FROM kv WHERE k = ? AND v = ?", k, JSON.stringify(was))).meta.changes === 1; },
    async note(text, at) { await run("INSERT INTO log (at, text) VALUES (?, ?)", at, text); await run("DELETE FROM log WHERE at < ?", at - 90 * DAY_MS); },
    async recent() { return (await db.prepare("SELECT at, text FROM log ORDER BY at DESC, rowid DESC LIMIT 12").all()).results; },
  };
}

const b64 = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));

export async function person(token, env, now, fetcher = fetch) {
  try {
    const [h, p, sig] = String(token ?? "").split(".");
    const head = JSON.parse(new TextDecoder().decode(b64(h))), claims = JSON.parse(new TextDecoder().decode(b64(p)));
    if (head.alg !== "RS256" || claims.iss !== `https://${env.ACCESS_TEAM}` || ![claims.aud].flat().includes(env.ACCESS_AUD)) return "";
    if (!(claims.exp * 1000 > now) || claims.nbf * 1000 > now + 30_000) return "";
    const { keys } = await (await fetcher(`https://${env.ACCESS_TEAM}/cdn-cgi/access/certs`)).json();
    const jwk = keys.find((k) => k.kid === head.kid);
    if (!jwk) return "";
    const alg = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };
    const key = await crypto.subtle.importKey("jwk", { kty: jwk.kty, n: jwk.n, e: jwk.e }, alg, false, ["verify"]);
    return (await crypto.subtle.verify(alg, key, b64(sig), bytes(`${h}.${p}`))) ? String(claims.email ?? "").toLowerCase() : "";
  } catch { return ""; }
}

export async function signed(raw, stamp, signature, secret, now) {
  if (!secret || !/^[0-9]{10}$/.test(stamp ?? "") || !/^[0-9a-f]{64}$/.test(signature ?? "") || Math.abs(now - stamp * 1000) > BEAT_SKEW_MS) return false;
  const key = await crypto.subtle.importKey("raw", bytes(secret), { name: "HMAC", hash: "SHA-256" }, false, ["verify"]);
  return crypto.subtle.verify("HMAC", key, Uint8Array.from(signature.match(/../g), (x) => parseInt(x, 16)), bytes(`${stamp}.${raw}`));
}

const sealKey = async (env) => crypto.subtle.importKey("raw", await crypto.subtle.digest("SHA-256", bytes(`panel:${env.BEAT_KEY}`)), "AES-GCM", false, ["encrypt", "decrypt"]);
async function seal(env, text) {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const out = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv }, await sealKey(env), bytes(text)));
  return btoa(String.fromCharCode(...iv, ...out));
}
async function unseal(env, text) {
  const all = b64(text);
  return new TextDecoder().decode(await crypto.subtle.decrypt({ name: "AES-GCM", iv: all.slice(0, 12) }, await sealKey(env), all.slice(12)));
}
const form = (env, fetcher, path, fields) => fetcher(`${env.PANEL_URL}/realms/scp/protocol/openid-connect/${path}`, { method: "POST", body: new URLSearchParams({ client_id: "scp", ...fields }) });

async function panelToken(env, db, now, fetcher) {
  const link = await db.get("panel");
  if (!link) throw new Error("not connected");
  const r = await form(env, fetcher, "token", { grant_type: "refresh_token", refresh_token: await unseal(env, link.token) });
  if (!r.ok) throw new Error(`sign-in refused (${r.status})`);
  const t = await r.json();
  await db.put("panel", { ...link, usedAt: now, token: t.refresh_token ? await seal(env, t.refresh_token) : link.token });
  return { access: t.access_token, server: link.server };
}

async function panelRestart(env, db, now, fetcher) {
  const { access, server } = await panelToken(env, db, now, fetcher);
  const r = await fetcher(`${env.PANEL_URL}/scp-core/api/v1/servers/${server}?stateOption=POWERCYCLE`, {
    method: "PATCH", headers: { authorization: `Bearer ${access}`, "content-type": "application/merge-patch+json" }, body: JSON.stringify({ state: "ON" }),
  });
  if (!r.ok) throw new Error(`restart refused (${r.status})`);
}

async function panelFinish(env, db, now, fetcher) {
  const ask = await db.get("panel-ask");
  if (!ask) return;
  const r = await form(env, fetcher, "token", { grant_type: "urn:ietf:params:oauth:grant-type:device_code", device_code: await unseal(env, ask.code) });
  const t = await r.json();
  if (!r.ok) {
    if (["authorization_pending", "slow_down"].includes(t.error) && now < ask.expires) return;
    await db.drop("panel-ask", ask);
    return db.note(`${env.PANEL_NAME} wasn't connected: the approval was refused or ran out`, now);
  }
  const servers = await (await fetcher(`${env.PANEL_URL}/scp-core/api/v1/servers`, { headers: { authorization: `Bearer ${t.access_token}` } })).json();
  await db.drop("panel-ask", ask);
  if (!Array.isArray(servers) || servers.length !== 1) return db.note(`${env.PANEL_NAME} wasn't connected: the account has ${servers?.length ?? "no"} servers, not one`, now);
  await db.put("panel", { token: await seal(env, t.refresh_token), server: servers[0].id, usedAt: now });
  await db.note(`${env.PANEL_NAME} was connected`, now);
}

export async function look(env, now, fetcher) {
  const one = async (url) => {
    try {
      const r = await fetcher(url, { redirect: "manual", signal: AbortSignal.timeout(8000), headers: { "user-agent": "CaseForge-rescue/1.0" } });
      await r.body?.cancel();
      return { ok: r.status > 0 && r.status < 500 };
    } catch { return { ok: false }; }
  };
  const asked = Object.entries(JSON.parse(env.OUTSIDE || "{}"));
  return { at: now, services: Object.fromEntries(await Promise.all(asked.map(async ([id, url]) => [id, await one(url)]))) };
}

async function tidy(db, now) {
  const c = await db.get("command");
  if (!c || now - c.at < (c.taken ? TAKEN_EXPIRES_MS : COMMAND_EXPIRES_MS)) return c;
  if (await db.drop("command", c)) await db.note(`${ACTIONS[c.action].name}: ${c.taken ? "the server didn't say how it went" : "the server didn't pick it up"}`, now);
  return null;
}

async function beat(req, env, db, now) {
  const raw = await req.text();
  if (raw.length > MAX_BEAT_BYTES || !(await signed(raw, req.headers.get("x-rescue-timestamp"), req.headers.get("x-rescue-signature"), env.BEAT_KEY, now))) return json({ error: "unauthorised" }, 401);
  let report;
  try { report = JSON.parse(raw); } catch { return json({ error: "bad report" }, 400); }
  if (report.services) await db.put("beat", { at: now, services: report.services });
  let c = await tidy(db, now);
  if (c?.taken && report.done?.id === c.id) {
    if (await db.drop("command", c)) await db.note(`${ACTIONS[c.action].name}: ${report.done.ok ? (c.action === "restart-server" ? "the server is restarting" : "done") : "it didn't work"}`, now);
    if (c.action === "diagnose") await db.put("answer", { at: now, text: String(report.answer ?? "The troubleshooter couldn't be started on the server. The buttons on this page still work.").slice(0, 4000) });
    c = null;
  }

  if (c && !c.taken && report.ready && (await db.swap("command", c, { ...c, taken: true }))) return json({ command: { id: c.id, action: c.action, ...(c.note ? { note: c.note } : {}) } });
  return json({ command: null });
}

async function press(action, note, who, env, db, now, fetcher) {
  const state = assess(await db.get("beat"), now, await db.get("outside")), pending = await tidy(db, now);
  const why = refusal(action, { state, pending, lastServerRestart: (await db.get("restarted"))?.at, now, isAdmin: who.isAdmin, panelReady: Boolean(await db.get("panel")) });
  if (why) return json({ message: why }, 409);
  const c = { id: crypto.randomUUID(), action, at: now, taken: false, ...(action === "diagnose" && typeof note === "string" && note.trim() ? { note: note.trim().slice(0, 500) } : {}) };
  if (!(await db.claim("command", c))) return json({ message: "Someone else has just pressed a button. Wait for that to finish." }, 409);
  await db.note(`${who.email} pressed ${ACTIONS[action].name}`, now);
  if (action === "restart-server") await db.put("restarted", { at: now });
  if (action === "diagnose") return json({ message: "It's looking. The answer appears on this page in about two minutes." });
  if (!state.silent) return json({ message: "Asked for. The server picks this up within a minute." });
  try {
    await panelRestart(env, db, now, fetcher);
    await db.note(`${env.PANEL_NAME} is restarting the server`, now);
    return json({ message: `${env.PANEL_NAME} is restarting the server. Give it five minutes.` });
  } catch (e) {
    await db.put("restarted", { at: 0 });
    await db.note(`${env.PANEL_NAME} didn't restart the server: ${e.message}`, now);
    return json({ message: `${env.PANEL_NAME} didn't accept the restart. Try again in a minute; if it fails again, restart it from ${env.PANEL_NAME}'s own site.` }, 502);
  } finally { await db.drop("command", c); }
}

async function email(env, subject, text, fetcher) {
  const r = await fetcher("https://api.resend.com/emails", {
    method: "POST", headers: { authorization: `Bearer ${env.RESEND_KEY}`, "content-type": "application/json" },
    body: JSON.stringify({ from: env.ALERT_FROM, to: [...list(env.ALERT_TO)], subject, text }),
  });
  if (!r.ok) throw new Error(`email refused (${r.status})`);
}

export async function tick(env, now, fetcher = fetch) {
  const db = store(env.DB);
  await tidy(db, now);
  const old = await db.get("answer");
  if (old && now - old.at > ANSWER_KEPT_MS) await db.drop("answer", old);
  await panelFinish(env, db, now, fetcher).catch((e) => console.error("panel connect", e.message));
  const link = await db.get("panel");
  let panelLost = false;
  if (link && now - link.usedAt > DAY_MS) await panelToken(env, db, now, fetcher).catch(() => { panelLost = true; });
  const outside = await look(env, now, fetcher);
  await db.put("outside", outside);
  const last = await db.get("beat");
  if (!last) return;
  const memory = await db.get("alerts"), found = alerts(assess(last, now, outside), memory, now);
  if (panelLost && now - (memory?.panelToldAt ?? 0) > 7 * DAY_MS) { found.panel = true; }
  found.memory.panelToldAt = found.panel ? now : memory?.panelToldAt ?? 0;
  const line = (names, verb) => names.map((n) => `${n} ${verb}`);
  const lines = [...line(found.down, "is down"), ...line(found.back, "is working again"), ...(found.panel ? [`The link to ${env.PANEL_NAME} has stopped working, so the rescue page can't restart a frozen server. Connect it again on the page`] : [])];
  if (lines.length) {

    await email(env, `${env.FIRM}: ${lines[0].split(",")[0]}`, `${lines.map((l) => `${l}.`).join("\n")}\n\nSee what's working, or restart something: https://${env.HOST}/`, fetcher);
    for (const l of [...line(found.down, "went down"), ...line(found.back, "came back")]) await db.note(l, now);
  }
  if (JSON.stringify(found.memory) !== JSON.stringify(memory)) await db.put("alerts", found.memory);
}

export async function handle(req, env, now = Date.now(), fetcher = fetch) {
  const url = new URL(req.url), db = store(env.DB), at = `${req.method} ${url.pathname}`;
  if (url.hostname !== env.HOST) return json({ error: "not found" }, 404);
  if (at === "POST /api/beat") return beat(req, env, db, now);
  if (at === "GET /api/beat") {
    const ran = (await db.get("outside"))?.at ?? 0;
    return json({ running: now - ran < 5 * 60_000 }, now - ran < 5 * 60_000 ? 200 : 503);
  }
  const who = { email: await person(req.headers.get("cf-access-jwt-assertion"), env, now, fetcher) };
  if (!who.email) return json({ message: "Sign in again." }, 401);
  who.isAdmin = list(env.ADMINS).has(who.email); who.isDev = list(env.DEVS).has(who.email);
  if (req.method === "POST") {
    if (req.headers.get("origin") !== `https://${env.HOST}`) return json({ message: "Refused." }, 403);
    if (at === "POST /api/action") {
      const asked = await req.json().catch(() => null);
      return press(asked?.action, asked?.note, who, env, db, now, fetcher);
    }
    if (at === "POST /api/panel" && who.isDev) {
      const r = await form(env, fetcher, "auth/device", { scope: "openid offline_access" }), d = await r.json().catch(() => ({}));
      const link = String(d.verification_uri_complete ?? "");
      if (!r.ok || !link.startsWith(`${env.PANEL_URL}/`)) return json({ message: `${env.PANEL_NAME} didn't answer. Try again in a minute.` }, 502);
      await db.put("panel-ask", { code: await seal(env, d.device_code), expires: now + d.expires_in * 1000 });
      return json({ url: link });
    }
  }
  if (at !== "GET /") return json({ error: "not found" }, 404);
  const state = assess(await db.get("beat"), now, await db.get("outside")), pending = await tidy(db, now), panelReady = Boolean(await db.get("panel")), last = (await db.get("restarted"))?.at;
  const blocked = {};
  for (const a of Object.keys(ACTIONS)) { const why = refusal(a, { state, pending, lastServerRestart: last, now, isAdmin: who.isAdmin, panelReady }); if (why) blocked[a] = why; }
  const nonce = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(16))));
  return new Response(render({ state, ...who, pending, blocked, log: await db.recent(), answer: who.isAdmin ? await db.get("answer") : null, links: JSON.parse(env.LINKS || "[]"), now, nonce, contact: env.CONTACT ?? "", panelReady, panelName: env.PANEL_NAME, firm: env.FIRM }), {
    headers: {
      "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff", "referrer-policy": "no-referrer",
      "content-security-policy": `default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`,
    },
  });
}

export default {
  fetch: (req, env) => handle(req, env),
  scheduled: (_event, env, ctx) => ctx.waitUntil(tick(env, Date.now())),
};
