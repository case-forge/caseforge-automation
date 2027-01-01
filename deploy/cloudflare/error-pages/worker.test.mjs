import assert from "node:assert/strict";
import test from "node:test";
import { handle } from "./worker.js";

const env = { STAFF_HOSTS: "crm.example.test,chat.example.test", RESCUE_URL: "https://rescue.example.test/" };
const open = (url, init = {}) => new Request(url, { headers: { accept: "text/html,*/*" }, ...init });
const answer = (status, body = "origin") => async () => new Response(body, { status });

test("a working site, its own errors and its redirects pass through as the same response", async () => {
  for (const status of [200, 302, 401, 404, 500]) {
    const res = new Response(status === 302 ? null : "x", { status });
    assert.equal(await handle(open("https://crm.example.test/a"), env, async () => res), res);
  }
});

test("staff get the rescue page; a client never sees it or an error number", async () => {
  for (const status of [502, 504, 521, 530]) {
    const staff = await handle(open("https://crm.example.test/a?b=1"), env, answer(status, "error code: 1033")), text = await staff.text();
    assert.equal(staff.status, 503); assert.ok(text.includes("https://rescue.example.test/") && text.includes('href="/a?b=1"') && !text.includes("1033"));
    const client = await (await handle(open("https://sign.example.test/t"), env, answer(status))).text();
    assert.ok(!client.includes("rescue") && !client.includes(String(status)));
  }
});

test("a script's request, a post and a picture keep the real error", async () => {
  for (const req of [new Request("https://crm.example.test/api", { headers: { accept: "application/json" } }), open("https://crm.example.test/a", { method: "POST" }), new Request("https://crm.example.test/p.png", { headers: { accept: "text/html,*/*", "sec-fetch-dest": "image" } })])
    assert.equal((await handle(req, env, answer(502))).status, 502);
});

test("no answer at all is the same page, and the address is escaped", async () => {
  const res = await handle(open('https://crm.example.test/?"><script>1</script>'), env, async () => { throw new Error("gone"); });
  assert.equal(res.status, 503); assert.ok(!(await res.text()).includes("<script>"));
});
