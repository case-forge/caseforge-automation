
import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { POST } from "./route";
import { stubRobotBoard } from "@/lib/stubNotifications";
import { stubOpsHealth } from "@/lib/stubOpsHealth";

const env = (name: string): string => ["CASEFORGE", "_", name].join("");

vi.mock("jose", () => ({ createRemoteJWKSet: () => "FAKE_JWKS_RESOLVER", jwtVerify: vi.fn() }));

const post = (body: unknown, headers: Record<string, string> = {}) =>
  new NextRequest("http://localhost/api/ops-health/dealt-with", { method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(body) });

function live(answer: Response) {
  vi.stubEnv(env("HUB_API_URL"), "http://hub.internal:8770");
  vi.stubEnv(env("CHAT_API_TOKEN"), "test-token-not-a-real-secret");
  vi.stubEnv(env("HUB_API_STUB"), "");
  const fetchMock = vi.fn().mockResolvedValue(answer);
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("POST /api/ops-health/dealt-with", () => {
  it("asks for an id, and refuses another site, before it calls the hub", async () => {
    const fetchMock = live(new Response("{}"));
    expect((await POST(post({}))).status).toBe(400);
    expect((await POST(post({ id: "3f9c1a7be204" }, { "Sec-Fetch-Site": "cross-site" }))).status).toBe(403);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards only the id, never a name from the browser, and keeps the token on the server", async () => {
    const fetchMock = live(new Response(JSON.stringify({ ok: true })));
    const res = await POST(post({ id: "3f9c1a7be204", by: "Someone Else" }));
    expect(res.status).toBe(200);
    expect(await res.text()).not.toContain("test-token");
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toBe("http://hub.internal:8770/client-viewer/ops-health/dealt-with");
    expect(JSON.parse(init.body)).toEqual({ id: "3f9c1a7be204" });
  });

  it("passes the hub's refusal back in words", async () => {
    live(new Response(JSON.stringify({ detail: "Only an administrator can do this" }), { status: 403 }));
    const res = await POST(post({ id: "3f9c1a7be204" }));
    expect(res.status).toBe(403);
    expect((await res.json()).error).toBe("Only an administrator can do this");
  });

  it("in stub mode clears the chosen alert on both pages and leaves the other", async () => {
    vi.stubEnv(env("HUB_API_STUB"), "1");
    const ids = () => stubOpsHealth("court")!.alerts.map((a) => a.dealt_with_id).filter(Boolean);
    const [first, second] = ids();
    expect(second).toBeTruthy();
    expect((await (await POST(post({ id: first }))).json()).ok).toBe(true);
    expect(ids()).toEqual([second]);
    expect(stubRobotBoard().ops.alerts.map((a) => a.dealt_with_id).filter(Boolean)).toEqual([second]);
    expect(stubOpsHealth("court")!.overall_severity).toBe("red");
    await POST(post({ id: second }));
    expect(stubOpsHealth("court")!.overall_severity).toBe("amber");
  });
});
