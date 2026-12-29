import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { GET, POST } from "./route";
import { POST as STATUS } from "./status/route";
import { HUB_STUB_ENV } from "@/lib/hubProxy";

afterEach(() => {
  vi.unstubAllEnvs();
});

const as = (role: string) => ({ cookie: `caseforge_stub_role=${role}` });
const post = (path: string, body: unknown, headers: Record<string, string> = {}) =>
  new NextRequest(`http://localhost${path}`, { method: "POST", headers: { "content-type": "application/json", ...headers }, body: JSON.stringify(body) });
const picture = { image: "aGk=" };

describe("/api/bug-reports", () => {
  it("takes a report from anyone signed in", async () => {
    vi.stubEnv(HUB_STUB_ENV, "1");
    for (const role of ["dev", "admin", "worker"]) expect((await POST(post("/api/bug-reports", picture, as(role)))).status).toBe(200);
  });

  it("refuses another site and a body with no picture", async () => {
    vi.stubEnv(HUB_STUB_ENV, "1");
    expect((await POST(post("/api/bug-reports", picture, { "sec-fetch-site": "cross-site" }))).status).toBe(403);
    expect((await POST(post("/api/bug-reports", {}))).status).toBe(400);
  });

  it("shows the open reports, and marks one done, for a developer only", async () => {
    vi.stubEnv(HUB_STUB_ENV, "1");
    const read = (role: string) => GET(new NextRequest("http://localhost/api/bug-reports", { headers: as(role) }));
    const change = { report_id: "a".repeat(32), status: "done" };
    expect((await read("dev")).status).toBe(200);
    expect((await STATUS(post("/api/bug-reports/status", change, as("dev")))).status).toBe(200);
    for (const role of ["admin", "worker"]) {
      expect((await read(role)).status).toBe(403);
      expect((await STATUS(post("/api/bug-reports/status", change, as(role)))).status).toBe(403);
    }
    expect((await STATUS(post("/api/bug-reports/status", { report_id: "x", status: "gone" }, as("dev")))).status).toBe(400);
  });
});
