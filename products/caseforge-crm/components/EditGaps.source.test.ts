
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const css = readFileSync(join(__dirname, "../app/globals.css"), "utf8");

describe("the gap under a box in the editor", () => {
  it("is the stack's own gap alone: inputs in a stack take no margin of their own", () => {
    expect(css).toContain(".edit-inline-stack { display: grid; gap: var(--sp-1); margin-top: var(--sp-1); }");
    expect(css).toContain(".edit-inline-stack > .edit-input { margin-top: 0; }");

    expect(css.indexOf(".edit-inline-stack > .edit-input")).toBeGreaterThan(css.indexOf(".detail-field--editing .edit-input { margin-top: var(--sp-1); }"));
  });

  it("is the same 4px under the chips of the Add matter list", () => {
    expect(css).toMatch(/\.edit-matter-select-group \{[^}]*row-gap: var\(--sp-1\);/);
    expect(css).toContain(".detail-field--editing .edit-matter-select-group .edit-input { margin-top: 0; }");
  });
});

describe("equal gaps at the screen scalings laptops use (owner, 2026-12-10)", () => {

  const root = 18;
  const rem = (name: string) => Number(css.match(new RegExp(`${name}: ([0-9.]+)rem;`))?.[1]) * root;

  it("makes the control height 32px and the gap 4px at the root size", () => {
    expect(rem("--control-h")).toBeCloseTo(32, 1);
    expect(rem("--sp-1")).toBeCloseTo(4, 1);
  });

  it.each([1, 1.25, 1.5, 1.75, 2])("lands the box and its gap on whole device pixels at %s scaling", (scale) => {
    for (const px of [rem("--control-h"), rem("--sp-1")]) {
      const device = px * scale;
      expect(Math.abs(device - Math.round(device))).toBeLessThan(0.05);
    }
  });
});
