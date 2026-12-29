import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { faviconColour, faviconHref, isMarkedTab, isPreviewHost, markedColour } from "./favicon";

describe("favicon colour", () => {
  it("is white on a dark theme and black on a light one", () => {
    expect(faviconColour("dark")).toBe("white");
    expect(faviconColour("light")).toBe("black");
  });

  it("points at the shipped files, with a version so a changed icon is fetched again", () => {
    expect(faviconHref("white")).toBe("/caseforge-favicon-white.svg?v=6");
    expect(faviconHref("black")).toBe("/caseforge-favicon-black.svg?v=6");
  });

  it("marks a tailnet address and the demo, never the live site", () => {
    expect(isMarkedTab("100.64.0.2", false)).toBe(true);
    expect(isMarkedTab("box.tail1234.ts.net", false)).toBe(true);
    expect(isMarkedTab("demo.example.test", true)).toBe(true);
    expect(isMarkedTab("crm.example.test", false)).toBe(false);
  });

  it("picks the anvil by name: tailnet blue (light) or yellow (dark), demo violet (light) or orange (dark)", () => {
    expect(markedColour("light", false)).toBe("blue");
    expect(markedColour("dark", false)).toBe("yellow");
    expect(markedColour("light", true)).toBe("violet");
    expect(markedColour("dark", true)).toBe("orange");
  });

  it("ships every anvil it can ask for, each filled with its own colour and nothing else", () => {
    const fills = { black: "#000000", white: "#ffffff", blue: "#2563eb", yellow: "#facc15", orange: "#fb923c", violet: "#7c3aed" };
    for (const [name, fill] of Object.entries(fills)) {
      const svg = readFileSync(fileURLToPath(new URL(`../public/caseforge-favicon-${name}.svg`, import.meta.url)), "utf8");
      expect(svg.match(/fill="[^"]+"/g)).toEqual([`fill="${fill}"`]);
    }
  });

  it("recolours nothing in the browser", () => {
    const src = readFileSync(fileURLToPath(new URL("../components/FaviconColour.tsx", import.meta.url)), "utf8");
    expect(src).not.toMatch(/fetch\(|data:image|recolour/i);
  });
});

describe("isPreviewHost", () => {
  it("is true for Tailscale's 100.64.0.0/10 range, .ts.net names and short machine names", () => {
    expect(isPreviewHost("100.64.0.1")).toBe(true);
    expect(isPreviewHost("100.127.255.254")).toBe(true);
    expect(isPreviewHost("Box.Tail1234.TS.NET")).toBe(true);
    expect(isPreviewHost("dev-laptop")).toBe(true);
  });

  it("is false for the live site, localhost and addresses outside the range", () => {
    expect(isPreviewHost("")).toBe(false);
    expect(isPreviewHost("localhost")).toBe(false);
    expect(isPreviewHost("100.63.0.1")).toBe(false);
    expect(isPreviewHost("100.128.0.1")).toBe(false);
    expect(isPreviewHost("10.0.0.5")).toBe(false);
    expect(isPreviewHost("crm.example.com")).toBe(false);
  });
});
