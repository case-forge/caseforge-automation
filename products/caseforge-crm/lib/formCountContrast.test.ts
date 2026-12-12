
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const css = (path: string) => readFileSync(fileURLToPath(new URL(path, import.meta.url)), "utf8");
const globals = css("../app/globals.css");
const caseflow = css("../app/caseflow.css");

function token(block: string, name: string): string {
  const m = new RegExp(`${name}:\\s*(#[0-9a-fA-F]{3,6})`).exec(block) ?? new RegExp(`${name}:\\s*(#[0-9a-fA-F]{3,6})`).exec(light);
  if (!m) throw new Error(`${name} not found`);
  const hex = m[1].slice(1);
  return hex.length === 3 ? hex.split("").map((c) => c + c).join("") : hex;
}

function luminance(hex: string): number {
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const light = globals.slice(globals.indexOf(":root {"), globals.indexOf("@media (prefers-color-scheme: dark)"));
const darkStart = globals.indexOf(':root[data-theme="dark"] {');
const dark = globals.slice(darkStart, globals.indexOf("}", darkStart + 400) + 1 + 4000);

describe("the form button's count, on the chosen button", () => {
  it("takes the chip's own text colour, for both its states", () => {
    expect(caseflow).toMatch(/\.aud-form-pick\[aria-pressed="true"\] \.aud-form-count[^{]*\{\s*color:\s*var\(--on-fill\);\s*\}/);
    expect(caseflow).toContain('.aud-form-pick[aria-pressed="true"][data-complete="true"] .aud-form-count');
  });

  it.each([
    ["light", light],
    ["dark", dark],
  ])("is at least 4.5:1 on the solid accent fill in the %s theme", (_name, block) => {
    expect(contrast(token(block, "--on-fill"), token(block, "--accent-solid"))).toBeGreaterThanOrEqual(4.5);
  });

  it("would have failed with the old colours: yellow and green on the solid accent fill are unreadable", () => {
    for (const block of [light, dark]) {
      const fill = token(block, "--accent-solid");
      expect(contrast(token(block, "--star-yellow"), fill)).toBeLessThan(3);
      expect(contrast(token(block, "--success"), fill)).toBeLessThan(3);
    }
  });
});
