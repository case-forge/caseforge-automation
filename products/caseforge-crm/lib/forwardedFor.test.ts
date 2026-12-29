import { describe, expect, it } from "vitest";
import { parseListenArgs, pinForwardedFor } from "./forwardedFor.mjs";

type FakeReq = { socket?: { remoteAddress?: string }; headers: Record<string, string | string[] | undefined> };

describe("pinForwardedFor", () => {
  it("replaces a forged address with the real peer", () => {
    const req: FakeReq = { socket: { remoteAddress: "192.0.2.2" }, headers: { "x-forwarded-for": "192.0.2.9" } };
    pinForwardedFor(req);
    expect(req.headers["x-forwarded-for"]).toBe("192.0.2.2");
  });

  it("sets it from the socket when the client sent none", () => {
    const req: FakeReq = { socket: { remoteAddress: "::ffff:192.0.2.2" }, headers: {} };
    pinForwardedFor(req);
    expect(req.headers["x-forwarded-for"]).toBe("::ffff:192.0.2.2");
  });

  it("drops the header when the socket has no address", () => {
    const req: FakeReq = { socket: {}, headers: { "x-forwarded-for": "192.0.2.9" } };
    pinForwardedFor(req);
    expect(req.headers["x-forwarded-for"]).toBeUndefined();
  });
});

describe("parseListenArgs", () => {
  it("reads -H and -p as next start does", () => {
    expect(parseListenArgs(["-H", "192.0.2.1", "-p", "3010"], {})).toEqual({ hostname: "192.0.2.1", port: 3010 });
    expect(parseListenArgs(["--hostname", "10.0.0.1", "--port", "3011"], {})).toEqual({ hostname: "10.0.0.1", port: 3011 });
  });

  it("defaults to loopback, never every interface", () => {
    expect(parseListenArgs([], {})).toEqual({ hostname: "127.0.0.1", port: 3000 });
    expect(parseListenArgs([], { PORT: "4000" })).toEqual({ hostname: "127.0.0.1", port: 4000 });
  });
});
