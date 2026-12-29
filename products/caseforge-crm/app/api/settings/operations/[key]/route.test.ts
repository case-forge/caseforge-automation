import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { PUT } from "./route";

vi.mock("jose", () => ({ createRemoteJWKSet: () => "FAKE_JWKS_RESOLVER", jwtVerify: vi.fn() }));

afterEach(() => {
  vi.unstubAllEnvs();
});

function put(key: string): Promise<Response> {
  const request = new NextRequest(`http://localhost/api/settings/operations/${encodeURIComponent(key)}`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ held: true }),
  });
  return PUT(request, { params: Promise.resolve({ key }) });
}

describe("PUT /api/settings/operations/[key]", () => {
  it("refuses a key that is not one lowercase word, so `..` cannot move the hub path", async () => {
    vi.stubEnv("CASEFORGE_HUB_API_STUB", "1");
    for (const key of ["..", ".", "a/b", "Auto", "", "x".repeat(65)]) {
      expect((await put(key)).status, key).toBe(404);
    }
  });

  it("still takes a real operation key", async () => {
    vi.stubEnv("CASEFORGE_HUB_API_STUB", "1");
    expect((await put("auto_draft_hold")).status).not.toBe(404);
  });
});
