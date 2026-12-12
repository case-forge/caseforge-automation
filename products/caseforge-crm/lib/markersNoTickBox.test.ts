import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const read = (path: string) => readFileSync(fileURLToPath(new URL(path, import.meta.url)), "utf8");
const css = read("../app/globals.css");
const board = read("../app/statusboard.css");

describe("the Details tab's markers show the value alone (owner, 2026-12-01)", () => {
  for (const file of ["MatterMarkers", "MatterMilestones", "LegalAidSection", "LexcelLetters"]) {
    it(`${file} draws no tick box, only a green value or Not recorded`, () => {
      const src = read(`../components/${file}.tsx`);
      expect(src).not.toContain("matter-marker-box");
      expect(src).not.toContain("IconCheck");
      expect(src).toContain("matter-marker-none");
      expect(src).toContain("Not recorded");
    });
  }

  it("makes a done value green like the status board's done date, and has no box rule left", () => {
    expect(css).not.toContain(".matter-marker-box");
    expect(css).toMatch(/\.matter-marker\[data-state="received"\] \.matter-marker-value \{\s*color: var\(--success\);/);
    expect(board).toMatch(/\.sb-compact-done \{ color: var\(--success\)/);
  });

});
