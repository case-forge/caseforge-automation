import assert from "node:assert/strict";
import { createHmac, generateKeyPairSync, createSign } from "node:crypto";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { SERVICES } from "./logic.js";
import { handle, tick } from "./worker.js";

const T = 1_800_000_000_000, MIN = 60_000, ADMIN = "admin@example.test", STAFF = "staff@example.test", DEV = "dev@example.test";
const { publicKey, privateKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
const jwk = { ...publicKey.export({ format: "jwk" }), kid: "k1" };
const b64 = (v) => Buffer.from(typeof v === "string" ? v : JSON.stringify(v)).toString("base64url");

function d1() {
  const db = new DatabaseSync(":memory:"); db.exec(JSON.parse(readFileSync(new URL("./worker.json", import.meta.url), "utf8")).schema);
  return { prepare: (sql) => ({ bind(...a) { this.a = a; return this; }, a: [],
    async first() { return db.prepare(sql).get(...this.a) ?? null; }, async all() { return { results: db.prepare(sql).all(...this.a) }; },
    async run() { return { meta: { changes: Number(db.prepare(sql).run(...this.a).changes) } }; } }) };
}
function world(panel = {}) {
  const calls = [];
  const env = { DB: d1(), HOST: "rescue.example.test", ACCESS_TEAM: "team.example.test", ACCESS_AUD: "aud", BEAT_KEY: "secret", RESEND_KEY: "r", ALERT_FROM: "a@example.test", ALERT_TO: DEV, ADMINS: `${ADMIN},${DEV}`, DEVS: DEV, PANEL_URL: "https://panel.example.test", PANEL_NAME: "Example Hosting", FIRM: "Firm", OUTSIDE: JSON.stringify({ ...Object.fromEntries(["microsoft", "outlook", "sending", "ai", "watcher", "invites"].map((id) => [id, "https://ms.example.test/"])), front: "https://front.example.test/", keys: "https://keys.example.test/" }) };
  const fetcher = async (url, init = {}) => {
    if (url.endsWith("/certs")) return Response.json({ keys: [jwk] });
    if (/\/\/(ms|front|keys)\./.test(url)) { if (panel.gone?.includes(url)) throw new Error("gone"); return new Response("x", { status: panel.bad?.includes(url) ? 530 : 401 }); }
    calls.push({ url, body: String(init.body ?? ""), method: init.method });
    if (url.includes("resend")) return new Response("{}", { status: panel.email ?? 200 });
    if (url.endsWith("/auth/device")) return Response.json({ device_code: "dc", expires_in: 600, verification_uri_complete: "https://panel.example.test/realms/scp/device?user_code=X" });
    if (url.endsWith("/token")) return panel.refuse ? Response.json({ error: "invalid_grant" }, { status: 400 }) : Response.json({ access_token: "at", refresh_token: "rt" });
    if (url.endsWith("/servers")) return Response.json(panel.servers ?? [{ id: 7 }]);
    return new Response(null, { status: 202 });
  };
  const jwt = (email, over = {}, now = T) => { const p = `${b64({ alg: "RS256", kid: "k1" })}.${b64({ iss: "https://team.example.test", aud: ["aud"], exp: now / 1000 + 600, email, ...over })}`; return `${p}.${createSign("RSA-SHA256").update(p).sign(privateKey).toString("base64url")}`; };
  const go = (path, { email, token, body, now = T, method = body === undefined ? "GET" : "POST", origin = "https://rescue.example.test", host = env.HOST, headers = {} } = {}) =>
    handle(new Request(`https://${host}${path}`, { method, headers: { origin, ...(email || token ? { "cf-access-jwt-assertion": token ?? jwt(email, {}, now) } : {}), ...headers }, body: body === undefined ? undefined : typeof body === "string" ? body : JSON.stringify(body) }), env, now, fetcher);
  const beat = (now, { down = [], done, answer, ready = true, key = "secret", skew = 0 } = {}) => {
    const raw = JSON.stringify({ services: Object.fromEntries(SERVICES.map((s) => [s.id, { ok: !down.includes(s.id) }])), done, answer, ready }), stamp = String(Math.floor((now + skew) / 1000));
    return go("/api/beat", { body: raw, now, headers: { "x-rescue-timestamp": stamp, "x-rescue-signature": createHmac("sha256", key).update(`${stamp}.${raw}`).digest("hex") } });
  };
  const press = async (action, email, now = T, note) => { const r = await go("/api/action", { email, body: { action, note }, now }); return [r.status, (await r.json()).message]; };
  return { env, calls, go, beat, press, jwt, tick: (now) => tick(env, now, fetcher) };
}

test("no page and no action without a valid sign-in for this application", async () => {
  const w = world();
  for (const token of [undefined, "x.y.z", w.jwt(ADMIN, { aud: ["other"] }), w.jwt(ADMIN, { iss: "https://evil.test" }), w.jwt(ADMIN, { exp: T / 1000 - 1 }), w.jwt(STAFF).split(".").with(1, w.jwt(ADMIN).split(".")[1]).join(".")]) {
    assert.equal((await w.go("/", { token })).status, 401);
    assert.equal((await w.go("/api/action", { token, body: { action: "restart-crm" } })).status, 401);
  }
  assert.equal((await w.go("/", { email: ADMIN, host: "x.workers.dev" })).status, 404);
});

test("a report must be signed with the key and fresh", async () => {
  const w = world();
  for (const bad of [{ key: "wrong" }, { skew: -5 * MIN }, { skew: 5 * MIN }]) assert.equal((await w.beat(T, bad)).status, 401);
  assert.equal((await w.beat(T)).status, 200);
});

test("staff can look but not press; another site cannot press for an administrator", async () => {
  const w = world(); await w.beat(T); await w.tick(T);
  const page = await (await w.go("/", { email: STAFF })).text();
  assert.ok(page.includes("Everything is working") && !page.includes("data-act="));
  assert.equal((await w.press("restart-crm", STAFF))[0], 409);
  assert.equal((await w.go("/api/action", { email: ADMIN, body: { action: "restart-crm" }, origin: "https://evil.test" })).status, 403);
  assert.equal((await (await w.beat(T + MIN)).json()).command, null);
});

test("a press reaches the server once, and its answer clears it", async () => {
  const w = world(); await w.beat(T);
  assert.equal((await w.press("restart-crm", ADMIN))[0], 200);
  assert.match((await w.press("restart-board", ADMIN))[1], /still running/);
  assert.equal((await (await w.beat(T + 10, { ready: false })).json()).command, null, "a finishing report never takes a new request");
  const { command } = await (await w.beat(T + MIN)).json();
  assert.equal(command.action, "restart-crm");
  assert.equal((await (await w.beat(T + MIN + 1)).json()).command, null);
  await w.beat(T + MIN + 2, { done: { id: command.id, ok: true }, ready: false });
  assert.match(await (await w.go("/", { email: ADMIN, now: T + 2 * MIN })).text(), /Restart the CRM: done/);
  assert.equal((await w.press("restart-board", ADMIN, T + 2 * MIN))[0], 200);
});

test("two presses at the same moment make one request", async () => {
  const w = world(); await w.beat(T);
  const got = await Promise.all([w.press("restart-crm", ADMIN), w.press("restart-board", DEV)]);
  assert.deepEqual(got.map((g) => g[0]).sort(), [200, 409]);
});

test("a frozen server is restarted through the hosting panel, once connected by the developer only", async () => {
  const w = world(); await w.beat(T); const late = T + 10 * MIN;
  assert.match((await w.press("restart-server", ADMIN, late))[1], /isn't set up/);
  assert.equal((await w.go("/api/panel", { email: ADMIN, method: "POST", now: late })).status, 404);
  assert.match((await (await w.go("/api/panel", { email: DEV, method: "POST", now: late })).json()).url, /^https:\/\/panel\.example\.test\//);
  await w.tick(late);
  assert.equal((await w.press("restart-server", ADMIN, late))[0], 200);
  const sent = w.calls.find((c) => c.method === "PATCH");
  assert.match(sent.url, /servers\/7\?stateOption=POWERCYCLE$/); assert.equal(sent.body, '{"state":"ON"}');
  assert.match((await w.press("restart-server", ADMIN, late + MIN))[1], /15 minutes/);
  const raw = await w.env.DB.prepare("SELECT v FROM kv WHERE k = 'panel'").first();
  assert.ok(!raw.v.includes('"rt"'), "the token is stored encrypted");
});

test("a hosting account with more than one server is not connected, so the wrong one is never restarted", async () => {
  const w = world({ servers: [{ id: 1 }, { id: 2 }] }); await w.beat(T);
  await w.go("/api/panel", { email: DEV, method: "POST" }); await w.tick(T);
  assert.equal(await w.env.DB.prepare("SELECT v FROM kv WHERE k = 'panel'").first(), null);
});

test("emails: one when it lasts, one when it ends, a failed email is tried again, none before the first report", async () => {
  const answers = { email: 500, bad: ["https://front.example.test/"] }, w = world(answers), mails = () => w.calls.filter((c) => c.url.includes("resend")).map((c) => JSON.parse(c.body));
  await w.tick(T); assert.equal(mails().length, 0);
  await w.beat(T);
  for (let m = 1; m <= 9; m++) await w.tick(T + m * MIN);
  await assert.rejects(w.tick(T + 11 * MIN)); assert.equal(mails().length, 1);
  answers.email = 200;
  for (let m = 12; m <= 60; m++) await w.tick(T + m * MIN);
  assert.equal(mails().length, 2); assert.match(mails()[1].subject, /The server is down/); assert.deepEqual(mails()[1].to, [DEV]);
  await w.beat(T + 61 * MIN); await w.tick(T + 61 * MIN); await w.tick(T + 62 * MIN);
  assert.equal(mails().length, 3); assert.match(mails()[2].subject, /The server is working again/);
});

test("a request the server never picks up is cleared after five minutes", async () => {
  const w = world(); await w.beat(T); await w.press("restart-crm", ADMIN);
  await w.beat(T + 4 * MIN, { ready: false }); await w.tick(T + 6 * MIN);
  assert.match(await (await w.go("/", { email: ADMIN, now: T + 6 * MIN })).text(), /didn&#39;t pick it up/);
});

test("the watcher is told whether the page's own job is running, and learns nothing else", async () => {
  const w = world(); assert.equal((await w.go("/api/beat")).status, 503, "never ran");
  await w.tick(T); const ok = await w.go("/api/beat", { now: T + MIN });
  assert.equal(ok.status, 200); assert.deepEqual(await ok.json(), { running: true });
  assert.equal((await w.go("/api/beat", { now: T + 6 * MIN })).status, 503);
});

test("the page looks for itself: a refusal is an answer, a 530 or silence is not", async () => {
  const w = world({ bad: ["https://front.example.test/"], gone: ["https://keys.example.test/"] }); await w.beat(T - 9 * MIN); await w.tick(T);
  const v = JSON.parse((await w.env.DB.prepare("SELECT v FROM kv WHERE k = 'outside'").first()).v).services;
  assert.deepEqual([v.microsoft.ok, v.front.ok, v.keys.ok], [true, false, false]);
  assert.match(await (await w.go("/", { email: STAFF })).text(), /The server isn&#39;t answering/);
});

test("the troubleshooter is asked once with what was typed, and only administrators see its answer, for a week", async () => {
  const w = world(); await w.beat(T); const at = (now, email) => w.go("/", { email, now }).then((r) => r.text());
  assert.equal((await w.press("diagnose", STAFF, T, "x"))[0], 409);
  assert.match((await w.press("diagnose", ADMIN, T, ` ${"n".repeat(900)}`))[1], /looking/);
  const { command } = await (await w.beat(T + MIN)).json();
  assert.deepEqual([command.action, command.note.length], ["diagnose", 500]);
  await w.beat(T + 2 * MIN, { done: { id: "another", ok: true }, answer: "STRAY", ready: false });
  await w.beat(T + 3 * MIN, { done: { id: command.id, ok: true }, answer: "FOUND <b>it", ready: false });
  const page = await at(T + 4 * MIN, ADMIN);
  assert.ok(page.includes("FOUND &lt;b&gt;it") && !page.includes("STRAY"));
  assert.ok(!(await at(T + 4 * MIN, STAFF)).includes("FOUND"));
  const later = T + 8 * 1440 * MIN; await w.beat(later); await w.tick(later);
  assert.ok(!(await at(later, ADMIN)).includes("FOUND"));
});

test("a restart never carries typed words to the server", async () => {
  const w = world(); await w.beat(T); await w.press("restart-crm", ADMIN, T, "words");
  assert.deepEqual(Object.keys((await (await w.beat(T + MIN)).json()).command), ["id", "action"]);
});
