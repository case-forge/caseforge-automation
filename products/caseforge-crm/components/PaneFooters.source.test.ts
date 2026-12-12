
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const read = (p: string) => readFileSync(join(__dirname, p), "utf8");

describe("no per-pane footers", () => {
  it("leaves the shell's own footer as the only one", () => {
    expect(read("../app/globals.css")).not.toContain("pane-footer");
    expect(read("Workspace.tsx")).not.toContain("PaneFooter");
    expect(read("Shell.tsx")).toContain('className="app-footer-line app-footer-credit"');
  });
});

describe("the footer is the words and the logo, with no box", () => {
  const css = read("../app/globals.css");
  const rule = (selector: string) => css.slice(css.indexOf(`${selector} {`), css.indexOf("}", css.indexOf(`${selector} {`)));
  it("has no border or background of its own (owner, 2026-11-30)", () => {
    const base = rule(".app-footer");
    expect(base).not.toContain("border");
    expect(base).not.toContain("background");
  });
  it("keeps a backing only as the calendar's overlay, in the page's own colour, so it still covers what it slides over", () => {
    expect(rule(".app-shell[data-gap-footer] > .app-footer")).toContain("background: var(--bg);");
  });
  it("draws the logo as tall as the capital letters and standing on the baseline, from the font's own cap height, so it is level in any font", () => {
    expect(css).toMatch(/\.app-footer-credit \{ display: flex; align-items: baseline;/);
    expect(css).toMatch(/\.app-footer-mark \{ height: 12px; height: 1\.2cap; transform: translateY\(0\.1cap\);/);
  });
});
