
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { fractionalSizes, newerThan } from "@/lib/fractionalSizes";

const CSS = readFileSync(join(__dirname, "../app/globals.css"), "utf8");
const BASELINE_PATH = join(__dirname, "fractionalSizes.baseline.json");
const baseline = JSON.parse(readFileSync(BASELINE_PATH, "utf8")) as string[];

describe("the detector", () => {
  it("flags a rem size that is not whole pixels at the 18px root, in size and spacing properties", () => {
    expect(fractionalSizes(".a { height: 1.7rem; }")).toEqual([".a | height: 1.7rem"]);
    expect(fractionalSizes(".a { padding: 0.35rem 1rem; }")).toEqual([".a | padding: 0.35rem 1rem"]);
    expect(fractionalSizes(".a { gap: 0.3rem; margin-top: 0.1rem; }")).toHaveLength(2);
  });

  it("passes whole pixels, including the spacing scale's own values, and what has nothing to line up against", () => {
    expect(fractionalSizes(".a { height: 2rem; padding: 0.2222rem 0.4444rem; gap: 1rem; }")).toEqual([]);
    expect(fractionalSizes(".a { height: var(--control-h); width: 50%; margin: 0 auto; }")).toEqual([]);
    expect(fractionalSizes(".a { font-size: 0.8rem; line-height: 1.35; width: clamp(10rem, 30vw, 22.5rem); }")).toEqual([]);
    expect(fractionalSizes(".a { --control-h: 1.7rem; }")).toEqual([]);
  });

  it("reads a rule inside @media with its own selector, and ignores comments", () => {
    expect(fractionalSizes("@media (max-width: 600px) { .b { min-height: 1.7rem; } }")).toEqual([".b | min-height: 1.7rem"]);
    expect(fractionalSizes("/* .c { height: 1.7rem; } */ .d { height: 2rem; }")).toEqual([]);
  });

  it("tells a new entry from one the baseline already holds, counting repeats", () => {
    expect(newerThan(["x", "x", "y"], ["x", "y"])).toEqual(["x"]);
    expect(newerThan(["x"], ["x", "x"])).toEqual([]);
  });
});

describe("the stylesheet", () => {
  const current = fractionalSizes(CSS);
  const added = newerThan(current, baseline);
  const fixed = newerThan(baseline, current);

  it("adds no size or spacing on a fractional pixel", () => {
    expect(
      added,
      [
        "These sizes are fractional pixels at the CRM's 18px root, so boxes that stack or sit side by side land 1 device pixel apart at 125%, 150% and 175% screen scaling:",
        ...added.map((entry) => `  ${entry}`),
        "Use a spacing token (var(--sp-1) is 4px, --sp-2 8px, --sp-3 12px, --sp-4 16px, --sp-5 24px, --sp-6 32px), var(--control-h) for a box height,",
        "or a rem value that is whole pixels at 18px (0.2222rem = 4px, 0.4444rem = 8px, 0.5556rem = 10px, 1rem = 18px). Do not add the line to the baseline.",
      ].join("\n"),
    ).toEqual([]);
  });

  it("has a baseline with nothing in it that has been fixed since", () => {
    if (process.env.UPDATE_FRACTIONAL_BASELINE === "1") {
      if (added.length) throw new Error("Refusing to update the baseline: it would have to add " + added.length + " new fractional size(s). Fix those instead.");
      writeFileSync(BASELINE_PATH, JSON.stringify(current, null, 2) + "\n");
      return;
    }
    expect(
      fixed,
      [
        `${fixed.length} fractional size(s) in the baseline are fixed. Shrink it:`,
        "  UPDATE_FRACTIONAL_BASELINE=1 npx vitest run lib/fractionalSizes.test.ts",
        ...fixed.map((entry) => `  ${entry}`),
      ].join("\n"),
    ).toEqual([]);
  });
});
