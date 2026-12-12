
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { FLAG_FIELDS, PILL_FLAGS } from "@/lib/types";
import { stubListFlags } from "@/lib/stub";

const read = (p: string) => readFileSync(join(__dirname, p), "utf8");
const css = read("../app/globals.css");
const FLAGS = [
  { name: "unsigned_ws", label: "Unsigned WS" },
  { name: "unsigned_loa", label: "Unsigned LOA" },
];

describe("the Unsigned WS and Unsigned LOA pills", () => {
  it("are status pills straight after No Response, labelled plainly, and the old single pill is gone", () => {
    const names = PILL_FLAGS.map((f) => f.name);
    expect(names.slice(names.indexOf("no_response") + 1, names.indexOf("no_response") + 3)).toEqual(["unsigned_ws", "unsigned_loa"]);
    for (const f of FLAGS) expect(PILL_FLAGS.find((p) => p.name === f.name)?.label).toBe(f.label);
    expect(names).not.toContain("unsigned");
    expect(FLAG_FIELDS.some((f) => f.name === "unsigned")).toBe(false);
  });

  it("are set and cleared by rules, not ticked in the Status box (owner, 2026-12-10), and the server knows the same names", () => {
    const server = readFileSync(join(__dirname, "../../../tools/vergil/client_edits.py"), "utf8");
    for (const f of FLAGS) {
      expect(FLAG_FIELDS.some((x) => x.name === f.name && x.label === f.label)).toBe(true);
      expect(server).toContain(`"${f.name}": "${f.label}"`);
    }
    const edits = read("ClientEdits.tsx");
    expect(edits).toContain('const STATUS_FLAG_NAMES = ["transferred", "dropped_out", "billed"];');
    expect(edits).toContain('const AUTOMATIC_FLAG_NAMES = new Set(["round_held", "no_response", "unsigned_ws", "unsigned_loa"]);');
    expect(edits).toContain("!AUTOMATIC_FLAG_NAMES.has(f.name)");
  });

  it("carries its flag's name on the pill, as a plain label and as a link", () => {
    const src = read("StatusFlagPill.tsx");
    expect(src.match(/data-flag=\{flag\.name\}/g)?.length).toBe(2);
  });

  it("show on the stub clients so they can be seen in a preview", () => {
    expect(stubListFlags("9002").unsigned_ws).toBe(true);
    expect(stubListFlags("9002").unsigned_loa).toBe(true);
    expect(stubListFlags("9003").no_response).toBe(true);
    expect(stubListFlags("9001").round_held).toBe(true);
    expect(stubListFlags("9004").unsigned_ws).toBeFalsy();
  });
});

describe("the yellow", () => {
  const rule = (selectorPart: string) => css.slice(css.indexOf(selectorPart), css.indexOf("}", css.indexOf(selectorPart)));

  it("colours No Response and both Unsigned pills on the results card and the client's title, in the palette's own yellow", () => {
    for (const where of ["result-card-status-flag", "detail-title-status-flag"]) {
      for (const flag of ["no_response", "unsigned_ws", "unsigned_loa"]) expect(css).toContain(`.${where}[data-flag="${flag}"]`);
    }
    const body = rule('.result-card-status-flag[data-flag="no_response"]');
    expect(body).toContain("color: var(--star-yellow);");
    expect(body).toContain("color-mix(in srgb, var(--star-yellow) 16%, transparent)");
  });

  it("uses a token both themes define, and invents no new colour", () => {
    expect(css.match(/--star-yellow:/g)?.length).toBeGreaterThanOrEqual(3);
    const selectors = css.match(/\.(?:result-card|detail-title)-status-flag\[data-flag="[a-z_0-9]+"\]/g) ?? [];
    expect(new Set(selectors).size).toBe(14);
    for (const flag of ["child"]) {
      const red = rule(`.result-card-status-flag[data-flag="${flag}"]`);
      expect(red).toContain("background: var(--error-bg);");
      expect(red).toContain("color: var(--error-fg);");
      expect(red).not.toMatch(/#[0-9a-f]{3,6}|rgb\(/i);
    }
    expect(rule('.result-card-status-flag[data-flag="unsigned_ws"]')).not.toMatch(/#[0-9a-f]{3,6}|rgb\(/i);
  });

  it("leaves the other status pills grey and C8 red", () => {
    expect(rule(".result-card-status-flag {")).toContain("background: var(--border);");
    expect(rule(".result-card-c8 {")).toContain("var(--error-fg)");
    expect(css).not.toContain('[data-flag="transferred"]');
    expect(css).not.toContain('[data-flag="billed"]');
  });
});
