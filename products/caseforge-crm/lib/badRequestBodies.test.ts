
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

vi.mock("jose", () => ({ createRemoteJWKSet: () => "FAKE_JWKS_RESOLVER", jwtVerify: vi.fn() }));

const API = join(__dirname, "..", "app", "api");
const READS_JSON = /request\.json\(\)|readJsonObject\(/;

const routes = readdirSync(API, { recursive: true, encoding: "utf-8" })
  .filter((f) => /(^|[\\/])route\.ts$/.test(f))
  .map((f) => ({ file: join(API, f), name: relative(API, join(API, f)).replace(/\\/g, "/").replace(/\/route\.ts$/, "") }))
  .map((r) => ({ ...r, source: readFileSync(r.file, "utf-8") }))
  .filter((r) => READS_JSON.test(r.source));

const NOT_OBJECTS: unknown[] = [null, [], 5, "text"];

function numbersForEveryField(source: string): Record<string, number> {
  const names = [...source.matchAll(/(?:payload|body|parsed|raw)\??\.([a-z_]+)|["']([a-z]+(?:_[a-z]+)+)["']/g)].map((m) => m[1] ?? m[2]);
  return Object.fromEntries(["matter_id", ...names].map((n) => [n, 5]));
}

type Handler = (request: NextRequest, context: unknown) => Promise<Response>;

async function send(handler: Handler, method: string, body: unknown): Promise<string> {
  const request = new NextRequest("http://localhost/api/x", {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  try {
    const res = await handler(request, { params: Promise.resolve({ key: "x" }) });
    return res.status >= 500 ? `answers ${res.status}` : "";
  } catch (err) {
    return `throws ${err instanceof Error ? err.message : String(err)}`;
  }
}

beforeEach(() => {
  vi.stubEnv("CASEFORGE_HUB_API_URL", "http://hub.internal:8770");
  vi.stubEnv("CASEFORGE_CHAT_API_TOKEN", "test-token-not-a-real-secret");
  vi.stubEnv("CASEFORGE_HUB_API_STUB", "");
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({})));
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("a bad request body is refused, never a 500", () => {
  it("finds the routes", () => {
    expect(routes.length).toBeGreaterThan(60);
  });

  it.each(routes)("$name", async ({ file, source }) => {
    const mod = (await import(  file)) as Record<string, Handler | undefined>;
    const faults: string[] = [];
    for (const method of ["POST", "PUT", "PATCH"]) {
      const handler = mod[method];
      if (!handler) continue;
      for (const body of [...NOT_OBJECTS, numbersForEveryField(source)]) {
        const fault = await send(handler, method, body);
        if (fault) faults.push(`${method} ${JSON.stringify(body).slice(0, 60)}: ${fault}`);
      }
    }
    expect(faults).toEqual([]);
  });
});

describe("a value that is not text is refused by name, never stored as a blank", () => {

  it.each([
    ["clients/parties/update", { matter_id: "435", party_id: "7", email_primary: 5 }, "email_primary must be text"],
    ["clients/parties/update", { matter_id: "435", party_id: "7", email_primary: null }, "email_primary must be text"],
    ["clients/parties", { matter_id: "435", role: "Respondent", name_first: 5 }, "name_first must be text"],
    ["clients/children/update", { matter_id: "435", child_id: "7", dob_iso: {} }, "dob_iso must be text"],
    ["clients/children", { matter_id: "435", name_first: ["A"] }, "name_first must be text"],
    ["clients/edits", { matter_id: "435", field_name: "phone_primary", new_value: 5 }, "new_value must be text"],
  ])("%s %j", async (name, body, error) => {
    const hub = vi.fn(async () => Response.json({}));
    vi.stubGlobal("fetch", hub);
    const mod = (await import(  join(API, name, "route.ts"))) as { POST: Handler };
    const res = await mod.POST(
      new NextRequest("http://localhost/api/x", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
      {},
    );
    expect(res.status).toBe(400);
    expect(await res.json()).toEqual({ error });
    expect(hub).not.toHaveBeenCalled();
  });
});
