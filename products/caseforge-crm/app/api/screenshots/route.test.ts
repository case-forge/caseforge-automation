import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { POST } from "./route";
import { HUB_STUB_ENV } from "@/lib/hubProxy";

afterEach(() => {
  vi.unstubAllEnvs();
});

function post(headers: Record<string, string> = {}, body: unknown = { image: "aGk=" }) {
  return new NextRequest("http://localhost/api/screenshots", { method: "POST", headers: { "content-type": "application/json", ...headers }, body: JSON.stringify(body) });
}

describe("POST /api/screenshots", () => {
  it("saves for a developer and refuses an administrator or a worker", async () => {
    vi.stubEnv(HUB_STUB_ENV, "1");
    expect((await POST(post())).status).toBe(200);
    for (const role of ["admin", "worker"]) expect((await POST(post({ cookie: `caseforge_stub_role=${role}` }))).status).toBe(403);
  });

  it("refuses another site and a body with no picture", async () => {
    vi.stubEnv(HUB_STUB_ENV, "1");
    expect((await POST(post({ "sec-fetch-site": "cross-site" }))).status).toBe(403);
    expect((await POST(post({}, {}))).status).toBe(400);
  });
});
