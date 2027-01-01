
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { POST } from "./route";

vi.mock("jose", () => ({ createRemoteJWKSet: () => "FAKE_JWKS_RESOLVER", jwtVerify: vi.fn() }));

function send(body: unknown): Promise<Response> {
  return POST(
    new NextRequest("http://localhost/api/clients/parties/update", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  );
}

beforeEach(() => {
  vi.stubEnv("CASEFORGE_HUB_API_URL", "http://hub.internal:8770");
  vi.stubEnv("CASEFORGE_CHAT_API_TOKEN", "test-token-not-a-real-secret");
  vi.stubEnv("CASEFORGE_HUB_API_STUB", "");
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("POST /api/clients/parties/update", () => {
  it.each(["", "   "])("sends a cleared email (%j) to the hub as an empty string, and nothing that was not sent", async (typed) => {
    const fetchSpy = vi.fn(async () => Response.json({ party_id: "7", email_primary: "" }));
    vi.stubGlobal("fetch", fetchSpy);

    const res = await send({ matter_id: "435", party_id: "7", email_primary: typed, note: "" });

    expect(res.status).toBe(200);
    expect(await res.json()).toMatchObject({ email_primary: "" });
    const [, init] = fetchSpy.mock.calls[0] as unknown as [URL, RequestInit];
    const sent = JSON.parse(init.body as string) as Record<string, string>;
    expect(sent.email_primary).toBe("");
    expect(Object.keys(sent).sort()).toEqual(["edited_by", "email_primary", "matter_id", "note", "party_id"]);
  });

  it("shows the hub's reason when it refuses", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ detail: [{ msg: "That is not allowed" }] }, { status: 422 })));
    const res = await send({ matter_id: "435", party_id: "7", email_primary: "" });
    expect(res.status).toBe(422);
    expect(await res.json()).toEqual({ error: "That is not allowed" });
  });
});
