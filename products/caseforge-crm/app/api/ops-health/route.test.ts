import { afterEach, describe, expect, it, vi } from "vitest";
import { jwtVerify } from "jose";
import { NextRequest } from "next/server";
import { GET } from "./route";
import { HUB_STUB_ENV, HUB_TOKEN_ENV, HUB_URL_ENV } from "@/lib/hubProxy";
import { ACCESS_AUD_ENV, ACCESS_TEAM_DOMAIN_ENV } from "@/lib/accessIdentity";

vi.mock("jose", () => ({ createRemoteJWKSet: () => "FAKE_JWKS_RESOLVER", jwtVerify: vi.fn() }));

function signedIn(): Record<string, string> {
  vi.stubEnv(ACCESS_TEAM_DOMAIN_ENV, "team.example.cloudflareaccess.com");
  vi.stubEnv(ACCESS_AUD_ENV, "aud-example");
  vi.mocked(jwtVerify).mockResolvedValue({ payload: { email: "person@example.test" } } as never);
  return { "Cf-Access-Jwt-Assertion": "valid.jwt.value" };
}

function hubAnswering(role: string, rest: (url: unknown, init?: RequestInit) => unknown) {
  return vi.fn((url: unknown, init?: RequestInit) =>
    String(url).endsWith("/client-viewer/role") ? Promise.resolve(new Response(JSON.stringify({ role }))) : rest(url, init),
  );
}

function live() {
  vi.stubEnv(HUB_URL_ENV, "http://hub.internal:8770");
  vi.stubEnv(HUB_TOKEN_ENV, "test-token-not-a-real-secret");
  vi.stubEnv(HUB_STUB_ENV, "");
}

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

function stubRequest(state?: string): NextRequest {
  return new NextRequest("http://localhost/api/ops-health", state ? { headers: { cookie: `caseforge_stub_ops_health=${state}` } } : {});
}

describe("GET /api/ops-health", () => {
  it("serves each stub state from the cookie, amber by default", async () => {
    vi.stubEnv("CASEFORGE_HUB_API_STUB", "1");
    expect((await (await GET(stubRequest())).json()).overall_severity).toBe("amber");
    expect((await (await GET(stubRequest("clear"))).json()).alerts).toEqual([]);
    expect((await (await GET(stubRequest("red"))).json()).overall_severity).toBe("red");
    expect((await (await GET(stubRequest("stale"))).json()).stale).toBe(true);
    expect((await (await GET(stubRequest("none"))).json()).available).toBe(false);
    expect((await GET(stubRequest("nonadmin"))).status).toBe(403);
  });

  it("forwards a developer to the hub with the token kept on the server, and passes a 403 through", async () => {
    live();
    const rest = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ available: true, alerts: [] })))
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "Admins only" }), { status: 403 }));
    vi.stubGlobal("fetch", hubAnswering("dev", rest));

    const ok = await GET(new NextRequest("http://localhost/api/ops-health", { headers: signedIn() }));
    expect(ok.status).toBe(200);
    expect(String(rest.mock.calls[0][0])).toBe("http://hub.internal:8770/client-viewer/ops-health");
    expect(rest.mock.calls[0][1].headers.Authorization).toBe("Bearer test-token-not-a-real-secret");
    expect(await ok.text()).not.toContain("test-token-not-a-real-secret");

    const refused = await GET(new NextRequest("http://localhost/api/ops-health", { headers: signedIn() }));
    expect(refused.status).toBe(403);
    expect(await refused.text()).not.toContain("alerts");
  });

  it("refuses an administrator and a worker without asking the hub for the snapshot", async () => {
    live();
    for (const role of ["admin", "worker"]) {
      const rest = vi.fn();
      vi.stubGlobal("fetch", hubAnswering(role, rest));
      expect((await GET(new NextRequest("http://localhost/api/ops-health", { headers: signedIn() }))).status).toBe(403);
      expect(rest).not.toHaveBeenCalled();
    }
  });
});
