import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { resetStubSendGateSafelist } from "@/lib/stubSendGateSafelist";
import { HUB_STUB_ENV } from "@/lib/hubProxy";
import { GET as PREVIEW } from "./preview/route";
import { GET, PUT } from "./route";

afterEach(() => {
  vi.unstubAllEnvs();
  resetStubSendGateSafelist();
});

const put = (body: unknown, cookie?: string) =>
  new NextRequest("http://localhost/api/settings/send-gate-safelist", {
    method: "PUT",
    body: typeof body === "string" ? body : JSON.stringify(body),
    headers: { "Content-Type": "application/json", ...(cookie ? { cookie } : {}) },
  });

describe("/api/settings/send-gate-safelist in stub mode", () => {
  it("lists the rows and keeps a tick", async () => {
    vi.stubEnv("CASEFORGE_HUB_API_STUB", "1");
    const first = await (await GET(new NextRequest("http://localhost/api/settings/send-gate-safelist"))).json();
    expect(first.items.map((i: { key: string }) => i.key)).toContain("statement_first");
    const saved = await PUT(put({ ticked: ["statement_first", "court_email"] }));
    expect(saved.status).toBe(200);
    const view = await saved.json();
    expect(view.items.find((i: { key: string }) => i.key === "court_email").state).toBe("no_rule");
    expect(view.items.find((i: { key: string }) => i.key === "court_chaser").ticked).toBe(false);
  });

  it("refuses a malformed body, an unknown kind and a non-admin", async () => {
    vi.stubEnv("CASEFORGE_HUB_API_STUB", "1");
    expect((await PUT(put("not json"))).status).toBe(400);
    expect((await PUT(put({ ticked: [1] }))).status).toBe(400);
    expect((await PUT(put({ ticked: ["nonsense"] }))).status).toBe(422);
    expect((await PUT(put({ ticked: [] }, "caseforge_stub_models_admin=0"))).status).toBe(403);
  });
});

describe("the email preview", () => {
  const read = (key: string, role = "dev") => PREVIEW(new NextRequest(`http://localhost/api/settings/send-gate-safelist/preview?key=${key}`, { headers: { cookie: `caseforge_stub_role=${role}` } }));
  it("is a locked-down page for a developer and refused to anyone else", async () => {
    vi.stubEnv(HUB_STUB_ENV, "1");
    const res = await read("court_chaser");
    expect(res.status).toBe(200);
    expect(res.headers.get("content-security-policy")).toMatch(/default-src 'none'.*sandbox/);
    expect(res.headers.get("content-security-policy")).not.toContain("allow-scripts");
    for (const role of ["admin", "worker"]) expect((await read("court_chaser", role)).status).toBe(403);
    expect((await read("../x")).status).toBe(400);
  });
});
