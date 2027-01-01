import assert from "node:assert/strict";
import test from "node:test";
import { ACTIONS, RESTARTS, SERVICES, alerts, assess, refusal } from "./logic.js";
import { layout, states, wires } from "./map.js";
import { render } from "./page.js";

const T = 1_800_000_000_000, MIN = 60_000;
const beat = (down = [], at = T) => ({ at, services: Object.fromEntries(SERVICES.map((s) => [s.id, { ok: !down.includes(s.id) }])) });
const seen = (down = [], at = T) => ({ at, services: Object.fromEntries([...SERVICES.map((s) => s.id), "front"].map((id) => [id, { ok: !down.includes(id) }])) });
const ask = (action, extra = {}) => refusal(action, { state: assess(beat(), T, seen()), pending: null, lastServerRestart: 0, now: T, isAdmin: true, ...extra });

test("a silent server is down and nothing about its parts is guessed", () => {
  for (const b of [null, beat([], T - 6 * MIN)]) {
    const s = assess(b, T);
    assert.equal(s.overall, "server-down");
    assert.ok(s.services.every((x) => x.state === "unknown"));
    assert.equal(s.suggested, "restart-server");
  }
});

test("a part the server left out is not known, never working", () => {
  const b = beat(); delete b.services.signing;
  assert.equal(assess(b, T, seen()).overall, "unsure");
});

test("one fault suggests its own small button; the database or many faults suggest the server", () => {
  assert.equal(assess(beat(["crm"]), T, seen(["crm"])).suggested, "restart-crm");
  assert.equal(assess(beat(["database", "crm"]), T, seen(["database", "crm"])).suggested, "restart-server");
  assert.equal(assess(beat(["crm", "signing", "board"]), T, seen(["crm", "signing", "board"])).suggested, "restart-server");
});

test("nothing is restarted, or suggested, while the key store is down", () => {
  const state = assess(beat(["keys", "crm"]), T, seen(["keys", "crm"]));
  assert.equal(state.suggested, null);
  for (const a of RESTARTS) assert.match(ask(a, { state }), /key store/);
  assert.equal(ask("diagnose", { state }), "", "looking is safe");
});

test("only an administrator, only a listed action, one at a time, and no second server restart too soon", () => {
  assert.equal(ask("restart-crm"), "");
  assert.match(ask("restart-crm", { isAdmin: false }), /administrator/);
  for (const a of ["rm -rf", "constructor", "", undefined]) assert.match(ask(a), /isn't something/);
  assert.match(ask("restart-crm", { pending: { action: "restart-board", at: T } }), /still running/);
  assert.match(ask("restart-server", { lastServerRestart: T - 5 * MIN }), /15 minutes/);
  const state = assess(null, T);
  assert.match(ask("restart-crm", { state }), /full restart/);
  assert.equal(ask("restart-server", { state }), "");
});

test("one email when a fault lasts, one when it ends, none for a blip", () => {
  let memory; const at = (m, down) => { const now = T + m * MIN; const r = alerts(assess(beat(down, now), now, seen(down, now)), memory, now); memory = r.memory; return [r.down, r.back]; };
  assert.deepEqual(at(0, ["crm"]), [[], []]);
  assert.deepEqual(at(2, []), [[], []], "a two-minute blip says nothing, then or after");
  assert.deepEqual(at(10, ["crm"]), [[], []]);
  assert.deepEqual(at(15, ["crm"]), [["The CRM"], []]);
  for (let m = 16; m < 600; m += 7) assert.deepEqual(at(m, ["crm"]), [[], []]);
  assert.deepEqual(at(600, []), [[], ["The CRM"]]);
});

test("a server that goes silent does not make its broken parts look fixed", () => {
  let r = alerts(assess(beat(["crm"]), T, seen(["crm"])), { since: { crm: T - 9 * MIN }, told: ["crm"] }, T);
  r = alerts(assess(null, T + MIN), r.memory, T + MIN);
  assert.deepEqual(r.back, []);
  r = alerts(assess(null, T + 7 * MIN), r.memory, T + 7 * MIN);
  assert.deepEqual([r.down, r.back], [["The server"], []]);
});

test("the page escapes what it is given and shows buttons to administrators only", () => {
  const base = { state: assess(beat(["crm"]), T, seen(["crm"])), pending: null, blocked: {}, now: T, nonce: "n", contact: "", email: "<b>x", log: [{ at: T, text: "<script>1" }] };
  const staff = render({ ...base, isAdmin: false }), admin = render({ ...base, isAdmin: true });
  assert.ok(!staff.includes("<b>x") && !staff.includes("<script>1"));
  assert.ok(!staff.includes("data-act=") && staff.includes("Ask an administrator"));
  for (const a of Object.keys(ACTIONS)) assert.ok(admin.includes(`data-act="${a}"`));
});

test("when the server is silent the page leads with the one button that can reach it", () => {
  const state = assess(null, T), blocked = {};
  for (const a of Object.keys(ACTIONS)) { const why = ask(a, { state }); if (why) blocked[a] = why; }
  const html = render({ state, isAdmin: true, pending: null, blocked, now: T, nonce: "n", contact: "", email: "a", log: [] });
  assert.match(html, /<button class="main" data-act="restart-server"[^>]*about="[^"]*">/);
  assert.equal(html.match(/ disabled>/g).length, 6);
});

test("the map shows every service in the list, marks what is down, and what that affects", () => {
  const now = states(assess(beat(["connection"]), T, seen(["connection"])));
  assert.deepEqual(Object.keys(now).sort(), ["server", ...SERVICES.map((s) => s.id).filter((id) => id !== "watcher")].sort());
  assert.deepEqual([now.connection, now.crm, now.signing, now.board, now.database], ["down", "hit", "hit", "hit", "up"]);
  const off = states(assess(null, T));
  assert.equal(off.server, "down"); assert.equal(off.crm, "unknown");
});

test("no two marks on the map touch, and none is cut off", () => {
  const spots = Object.values(layout());
  spots.forEach(([x, y], i) => { assert.ok(x > 60 && x < 660 && y > 30 && y < 570, `${x},${y}`); spots.slice(i + 1).forEach(([a, b]) => assert.ok(Math.hypot(x - a, y - b) > 90, `${x},${y} and ${a},${b}`)); });
});

test("another company's outage never suggests restarting the firm's server", () => {
  assert.equal(assess(beat(["microsoft", "outlook", "sending", "ai"]), T, seen(["microsoft", "outlook", "sending", "ai"])).suggested, null);
  assert.equal(assess(beat(["ai", "crm"]), T, seen(["ai", "crm"])).suggested, "restart-crm");
});

test("no line on the map runs through a service it has nothing to do with", () => {
  const at = layout();
  for (const [a, b] of wires()) for (const [id, [x, y]] of Object.entries(at)) {
    if (id === a || id === b) continue;
    const [x1, y1] = at[a], [x2, y2] = at[b], along = Math.max(0, Math.min(1, ((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)) / ((x2 - x1) ** 2 + (y2 - y1) ** 2)));
    assert.ok(Math.hypot(x - x1 - along * (x2 - x1), y - y1 - along * (y2 - y1)) > 40, `${a} to ${b} passes ${id}`);
  }
});

test("a silent server does not hide what can be seen from outside", () => {
  const s = assess(null, T, seen(["front", "ai"])), of = Object.fromEntries(s.services.map((x) => [x.id, x.state]));
  assert.deepEqual([s.overall, of.microsoft, of.keys, of.ai, of.crm, of.database], ["server-down", "up", "up", "down", "unknown", "unknown"]);
  assert.equal(s.suggested, "restart-server");
  const stale = assess(null, T, seen([], T - 6 * MIN));
  assert.ok(stale.services.every((x) => x.state === "unknown"), "an old look proves nothing");
});

test("a server that still answers a client has only stopped reporting, and a restart is not suggested", () => {
  const s = assess(beat([], T - 9 * MIN), T, seen());
  assert.deepEqual([s.overall, s.suggested], ["reports-stopped", null]);
  const r = alerts(s, { since: { reports: T - 9 * MIN }, told: [] }, T);
  assert.deepEqual(r.down, ["The server's reporting"]);
});

test("restarts stay refused while the server is silent and the key store is seen to be down from outside", () => {
  assert.match(ask("restart-server", { state: assess(null, T, seen(["keys", "front"])) }), /key store/);
});

test("another company's outage is still emailed, once, while the server is silent", () => {
  const s = assess(null, T, seen(["microsoft", "front"])), old = T - 9 * MIN;
  const r = alerts(s, { since: { microsoft: old, server: old }, told: ["server"] }, T);
  assert.deepEqual([r.down, r.back], [["Microsoft sign-in"], []]);
});

test("the troubleshooter needs an administrator, a server that reports and OpenRouter, and runs once at a time", () => {
  assert.equal(ask("diagnose"), "");
  assert.match(ask("diagnose", { isAdmin: false }), /administrator/);
  assert.match(ask("diagnose", { pending: { action: "diagnose" } }), /already looking/);
  assert.match(ask("restart-crm", { pending: { action: "diagnose" } }), /still running/);
  assert.match(ask("diagnose", { state: assess(null, T, seen()) }), /isn't reporting/);
  assert.match(ask("diagnose", { state: assess(beat(["ai"]), T, seen(["ai"])) }), /OpenRouter is down/);
});

test("the answer cannot put its own markup on the page, and the sites are linked", () => {
  const html = render({ state: assess(beat(), T, seen()), isAdmin: true, pending: null, blocked: {}, now: T, nonce: "n", contact: "", email: "a", log: [], answer: { at: T, text: "## Cause\n\n**It** `x<y>` <img src=x onerror=1> [a](javascript:1)" }, links: [["CRM", "https://crm.example.test/"]] });
  assert.ok(html.includes("<strong>It</strong> <code>x&lt;y&gt;</code>") && html.includes("<strong>Cause</strong>"));
  assert.ok(!html.includes("<img") && !html.includes('href="javascript'));
  assert.ok(html.includes('<a href="https://crm.example.test/">CRM</a>'));
});
