import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const read = (name: string) => readFileSync(resolve(__dirname, name), "utf8");

describe("the call-first notice", () => {
  const alert = read("CallFirstAlert.tsx");
  it("looks like the portal alert and carries the number as a tap-to-call link", () => {
    expect(alert).toContain('className="portal-alert"');
    expect(alert).toContain("portal-alert-text");
    expect(alert).toContain("href={`tel:");
    expect(alert).toContain("I have called");
  });
  it("opens no note and no hearing, raises no pill and holds nothing up", () => {
    expect(alert).not.toMatch(/window\.open|router|useRouter|href="\/|onOpen|setHearing|attendance note/i);
    expect(read("DetailPanel.tsx")).toContain("<CallFirstAlert");
    expect(read("DetailPanel.tsx")).not.toMatch(/callFirst.*disabled|disabled.*callFirst/i);
  });
  it("keeps the tick for everyone through the hub, not in one browser", () => {
    expect(alert).toContain('fetch("/api/court-route"');
    expect(alert).not.toContain("localStorage");
    expect(read("../app/api/court-route/route.ts")).toContain("/client-viewer/court-route/called");
  });
  it("shows only while the hub says so and says nothing when it cannot be read", () => {
    expect(alert).toContain("route?.show");
    expect(alert).toContain(".catch(() => live && setRoute(null))");
  });
});
