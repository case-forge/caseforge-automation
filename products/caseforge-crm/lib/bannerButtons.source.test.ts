import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

describe("banner buttons run on with the text", () => {
  it("is declared after the three banners' own rules, so it wins, and makes the button inline", () => {
    const rule = css.indexOf(".update-banner,\n.wetransfer-banner,\n.session-stale-banner { display: block");
    expect(rule).toBeGreaterThan(-1);
    for (const base of [".update-banner {", ".wetransfer-banner {", ".session-stale-banner {"]) {
      expect(css.indexOf(base), base).toBeGreaterThan(-1);
      expect(rule, base).toBeGreaterThan(css.indexOf(base));
    }
    expect(css).toContain(".session-stale-banner > .cf-btn { display: inline-flex; vertical-align: middle;");
  });
});
