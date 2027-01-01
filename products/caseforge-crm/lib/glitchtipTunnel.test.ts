import { afterEach, describe, expect, it, vi } from "vitest";
import { POST } from "@/app/api/glitchtip-tunnel/route";
import { ACCESS_AUD_ENV, ACCESS_TEAM_DOMAIN_ENV } from "./accessIdentity";
import { reportBackendFailure, routeName } from "./backendFailure";
import { envelopeUrl, filterEnvelope, MAX_ENVELOPE_BYTES, parseDsn } from "./glitchtipTunnel";

const DSN = "http://abc123@glitchtip.example.invalid:8140/1";
const allowed = parseDsn(DSN)!;

function envelope(opts: { dsn?: string; type?: string; event?: object } = {}): string {
  const event = opts.event ?? { message: "boom", request: { url: "https://crm.example.invalid/api/clients/search?q=jane%20example&limit=5" } };
  const payload = JSON.stringify(event);
  return [
    JSON.stringify({ event_id: "e1", dsn: opts.dsn ?? DSN }),
    JSON.stringify({ type: opts.type ?? "event", length: payload.length }),
    payload,
  ].join("\n") + "\n";
}

describe("parseDsn", () => {
  it("reads origin, project and key, and refuses anything else", () => {
    expect(allowed).toEqual({ origin: "http://glitchtip.example.invalid:8140", projectId: "1", key: "abc123" });
    expect(envelopeUrl(allowed)).toBe("http://glitchtip.example.invalid:8140/api/1/envelope/?sentry_key=abc123");
    expect(parseDsn("")).toBeNull();
    expect(parseDsn("not a url")).toBeNull();
    expect(parseDsn("http://glitchtip.example.invalid/1")).toBeNull();
  });
});

describe("filterEnvelope", () => {
  it("forwards an error event with the search term redacted and the stale length dropped", () => {
    const out = filterEnvelope(envelope(), allowed);
    expect(out.ok).toBe(true);
    if (!out.ok) return;
    expect(out.body).toContain("q=%5Bredacted%5D");
    expect(out.body).not.toContain("jane");
    expect(out.body).toContain("limit=5");
    expect(JSON.parse(out.body.split("\n")[1])).toEqual({ type: "event" });
  });

  it("rejects an envelope for another project or key (not an open relay)", () => {
    expect(filterEnvelope(envelope({ dsn: "http://abc123@glitchtip.example.invalid:8140/2" }), allowed)).toMatchObject({ ok: false, status: 403 });
    expect(filterEnvelope(envelope({ dsn: "http://other@glitchtip.example.invalid:8140/1" }), allowed)).toMatchObject({ ok: false, status: 403 });
    expect(filterEnvelope(envelope({ dsn: "" }), allowed)).toMatchObject({ ok: false, status: 403 });
  });

  it("forwards only error events, nothing else", () => {
    for (const type of ["transaction", "attachment", "session", "replay_event"]) {
      expect(filterEnvelope(envelope({ type }), allowed)).toMatchObject({ ok: false, status: 400 });
    }
  });

  it("refuses garbage and an oversized body", () => {
    expect(filterEnvelope("not json", allowed)).toMatchObject({ ok: false, status: 400 });
    expect(filterEnvelope(JSON.stringify({ dsn: DSN }) + "\n", allowed)).toMatchObject({ ok: false, status: 400 });
    expect(filterEnvelope("x".repeat(MAX_ENVELOPE_BYTES + 1), allowed)).toMatchObject({ ok: false, status: 413 });
  });
});

describe("the tunnel route", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  const post = (body: string) => POST(new Request("https://crm.example.invalid/api/glitchtip-tunnel", { method: "POST", body }));

  it("does nothing when error reporting is not configured", async () => {
    vi.stubEnv("GLITCHTIP_DSN", "");
    expect((await post(envelope())).status).toBe(204);
  });

  it("forwards a scrubbed event to the stub GlitchTip, with q redacted", async () => {
    vi.stubEnv("GLITCHTIP_DSN", DSN);
    const seen: { url: string; body: string }[] = [];
    vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
      seen.push({ url, body: String(init.body) });
      return new Response(null, { status: 200 });
    });
    const res = await post(envelope());
    expect(res.status).toBe(200);
    expect(seen).toHaveLength(1);
    expect(seen[0].url).toBe("http://glitchtip.example.invalid:8140/api/1/envelope/?sentry_key=abc123");
    expect(seen[0].body).not.toContain("jane");
  });

  it("rejects an envelope for another project without calling GlitchTip", async () => {
    vi.stubEnv("GLITCHTIP_DSN", DSN);
    const fetched = vi.fn();
    vi.stubGlobal("fetch", fetched);
    const res = await post(envelope({ dsn: "http://abc123@glitchtip.example.invalid:8140/9" }));
    expect(res.status).toBe(403);
    expect(fetched).not.toHaveBeenCalled();
  });

  it("answers 502 when GlitchTip cannot be reached", async () => {
    vi.stubEnv("GLITCHTIP_DSN", DSN);
    vi.stubGlobal("fetch", async () => {
      throw new Error("down");
    });
    expect((await post(envelope())).status).toBe(502);
  });
});

describe("backend failure reports", () => {
  it("name the route with ids made :id and no query, so no client name or search term can be in it", () => {
    expect(routeName("/client-viewer/matter/636/parties?q=jane%20example")).toBe("/client-viewer/matter/:id/parties");
    expect(routeName("/client-viewer/search")).toBe("/client-viewer/search");
  });

  it("report only a 5xx, and only when error reporting is on", async () => {
    vi.stubEnv("GLITCHTIP_DSN", "");
    expect(() => reportBackendFailure("/x", 503)).not.toThrow();
    vi.unstubAllEnvs();
  });
});

describe("a failing hub call in a proxy route", () => {
  it("is reported with the route name and status through the one shared helper", async () => {
    const seen: unknown[] = [];
    vi.doMock("@sentry/nextjs", () => ({ captureMessage: (message: string, options: unknown) => seen.push([message, options]) }));
    vi.stubEnv("GLITCHTIP_DSN", DSN);
    vi.resetModules();
    const { reportBackendFailure: report } = await import("./backendFailure");
    report("/client-viewer/matter/636/parties?q=jane", 502);
    report("/client-viewer/matter/636/parties", 404);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(seen).toEqual([["Backend failure 502 on /client-viewer/matter/:id/parties", { level: "error", tags: { route: "/client-viewer/matter/:id/parties", status: "502" } }]]);
    vi.unstubAllEnvs();
    vi.doUnmock("@sentry/nextjs");
  });

  it("is reported at most once per route per minute, so a hub restart is not a flood", async () => {
    const seen: [string, { tags: Record<string, string> }][] = [];
    vi.doMock("@sentry/nextjs", () => ({ captureMessage: (message: string, options: { tags: Record<string, string> }) => seen.push([message, options]) }));
    vi.stubEnv("GLITCHTIP_DSN", DSN);
    vi.resetModules();
    const { reportBackendFailure: report, REPORT_WINDOW_MS } = await import("./backendFailure");
    const t0 = 1_000_000;
    for (let i = 0; i < 50; i += 1) report(`/client-viewer/matter/${i}/parties`, 503, t0 + i);
    report("/client-viewer/search?q=jane", 502, t0);
    report("/client-viewer/matter/7/parties", 503, t0 + REPORT_WINDOW_MS - 1);
    report("/client-viewer/matter/7/parties", 502, t0 + REPORT_WINDOW_MS);
    await vi.waitFor(() => expect(seen).toHaveLength(3), { timeout: 5000 });
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(seen.map(([message]) => message)).toEqual([
      "Backend failure 503 on /client-viewer/matter/:id/parties",
      "Backend failure 502 on /client-viewer/search",
      "Backend failure 502 on /client-viewer/matter/:id/parties",
    ]);
    expect(seen[0][1].tags.suppressed).toBeUndefined();
    expect(seen[2][1].tags.suppressed).toBe("50");
    vi.unstubAllEnvs();
    vi.doUnmock("@sentry/nextjs");
  });
});

describe("the tunnel route's safeguards", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it("refuses a cross-site write without calling GlitchTip", async () => {
    vi.stubEnv("GLITCHTIP_DSN", DSN);
    const fetched = vi.fn();
    vi.stubGlobal("fetch", fetched);
    const url = "https://crm.example.invalid/api/glitchtip-tunnel";
    const bySite = await POST(new Request(url, { method: "POST", body: envelope(), headers: { "sec-fetch-site": "cross-site" } }));
    const byOrigin = await POST(new Request(url, { method: "POST", body: envelope(), headers: { origin: "https://evil.example.invalid", host: "crm.example.invalid" } }));
    expect(bySite.status).toBe(403);
    expect(byOrigin.status).toBe(403);
    expect(fetched).not.toHaveBeenCalled();
  });

  it("forwards only to the configured origin, whatever host the envelope's own DSN names", async () => {
    vi.stubEnv("GLITCHTIP_DSN", DSN);
    const urls: string[] = [];
    vi.stubGlobal("fetch", async (url: string) => {
      urls.push(url);
      return new Response(null, { status: 200 });
    });
    const res = await POST(
      new Request("https://crm.example.invalid/api/glitchtip-tunnel", { method: "POST", body: envelope({ dsn: "http://abc123@attacker.example.invalid:9999/1" }) }),
    );
    expect(res.status).toBe(200);
    expect(urls).toEqual(["http://glitchtip.example.invalid:8140/api/1/envelope/?sentry_key=abc123"]);
  });

  it("never puts the DSN or its key in a response or the log", async () => {
    vi.stubEnv("GLITCHTIP_DSN", DSN);
    vi.stubGlobal("fetch", async () => {
      throw new Error(`connect failed to ${DSN}`);
    });
    const logged: string[] = [];
    const spies = (["log", "info", "warn", "error"] as const).map((level) =>
      vi.spyOn(console, level).mockImplementation((...args: unknown[]) => void logged.push(args.map(String).join(" "))),
    );
    const post = (body: string) => POST(new Request("https://crm.example.invalid/api/glitchtip-tunnel", { method: "POST", body }));
    const responses = [await post(envelope()), await post(envelope({ dsn: "http://other@glitchtip.example.invalid:8140/1" })), await post("not json")];
    const text = (await Promise.all(responses.map((r) => r.text()))).join(" ") + logged.join(" ");
    spies.forEach((spy) => spy.mockRestore());
    expect(text).not.toContain("abc123");
    expect(text).not.toContain("glitchtip.example.invalid");
  });
});

describe("who may send a report", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
  });

  async function report(headers: Record<string, string>) {
    vi.stubEnv("GLITCHTIP_DSN", DSN);
    vi.stubEnv(ACCESS_TEAM_DOMAIN_ENV, "team.example.invalid");
    vi.stubEnv(ACCESS_AUD_ENV, "test-aud");
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const urls: string[] = [];
    vi.stubGlobal("fetch", async (url: string | URL) => {
      urls.push(String(url));
      if (!String(url).includes("/envelope/")) throw new Error("keys unreachable");
      return new Response(null, { status: 200 });
    });
    const res = await POST(new Request("https://crm.example.invalid/api/glitchtip-tunnel", { method: "POST", body: envelope(), headers }));
    return { status: res.status, forwarded: urls.some((u) => u.includes("/envelope/")) };
  }

  it.each([
    ["through the public address with no sign-in token", { "Cf-Connecting-Ip": "203.0.113.9" }],
    ["with a plain email header and no sign-in token", { "Cf-Access-Authenticated-User-Email": "someone@example.invalid" }],
  ])("refuses one sent %s", async (_name, headers) => {
    expect(await report(headers as Record<string, string>)).toEqual({ status: 403, forwarded: false });
  });

  it("keeps one from a signed-in person whose token cannot be checked, so an outage still reports its errors", async () => {
    expect(await report({ "Cf-Connecting-Ip": "203.0.113.9", "Cf-Access-Jwt-Assertion": "not.a.token" })).toEqual({ status: 200, forwarded: true });
  });

  it("keeps one from the tailnet, which carries no sign-in headers", async () => {
    expect(await report({})).toEqual({ status: 200, forwarded: true });
  });
});

describe("the size limit when no Content-Length is sent", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  const CHUNK = 64 * 1024;

  function streamed(bytes: Uint8Array, step = CHUNK) {
    const read = { bytes: 0 };
    const body = new ReadableStream<Uint8Array>({
      pull(controller) {
        if (read.bytes >= bytes.length) return controller.close();
        const piece = bytes.slice(read.bytes, read.bytes + step);
        read.bytes += piece.length;
        controller.enqueue(piece);
      },
    });
    const init = { method: "POST", body, duplex: "half" } as RequestInit;
    return { read, request: new Request("https://crm.example.invalid/api/glitchtip-tunnel", init) };
  }

  it("refuses a body over the limit and stops reading it there", async () => {
    vi.stubEnv("GLITCHTIP_DSN", DSN);
    const forwarded = vi.fn(async () => new Response(null, { status: 200 }));
    vi.stubGlobal("fetch", forwarded);
    const { read, request } = streamed(new Uint8Array(5 * 1024 * 1024).fill(97));
    expect(request.headers.get("content-length")).toBeNull();
    const res = await POST(request);
    expect(res.status).toBe(413);
    expect(read.bytes).toBeLessThanOrEqual(MAX_ENVELOPE_BYTES + 2 * CHUNK);
    expect(forwarded).not.toHaveBeenCalled();
  });

  it("still forwards a report within the limit, a character split between two pieces included", async () => {
    vi.stubEnv("GLITCHTIP_DSN", DSN);
    let sent = "";
    vi.stubGlobal("fetch", async (_url: string, init: RequestInit) => {
      sent = String(init.body);
      return new Response(null, { status: 200 });
    });
    const res = await POST(streamed(new TextEncoder().encode(envelope({ event: { message: "caf\u00e9 \u00a35 \u2713" } })), 1).request);
    expect(res.status).toBe(200);
    expect(sent).toContain("caf\u00e9 \u00a35 \u2713");
  });
});

describe("a malformed envelope is refused, never a 500", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });
  const header = JSON.stringify({ event_id: "e1", dsn: DSN });
  it.each([
    ["a null header", "null\n"],
    ["a null item header", `${header}\nnull\n{}\n`],
    ["a null event", `${header}\n{"type":"event"}\nnull\n`],
  ])("%s", async (_name, body) => {
    vi.stubEnv("GLITCHTIP_DSN", DSN);
    const forwarded = vi.fn(async () => new Response(null, { status: 200 }));
    vi.stubGlobal("fetch", forwarded);
    const res = await POST(new Request("https://crm.example.invalid/api/glitchtip-tunnel", { method: "POST", body }));
    expect(res.status).toBeGreaterThanOrEqual(400);
    expect(res.status).toBeLessThan(500);
    expect(forwarded).not.toHaveBeenCalled();
  });
});
