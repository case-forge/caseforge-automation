
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const SOURCE = readFileSync(fileURLToPath(new URL("./gameHost.ts", import.meta.url)), "utf8");
const UNLOAD = SOURCE.slice(SOURCE.indexOf("export function unloadGame"), SOURCE.indexOf("async function start"));

describe("gameHost.ts unloadGame", () => {
  it("is exported and calls the game's destroy hook only if it is a function", () => {
    expect(SOURCE).toContain("export function unloadGame(): void");
    expect(UNLOAD).toContain("__TRAINING_DESTROY__");
    expect(UNLOAD).toContain('typeof w.__TRAINING_DESTROY__ === "function"');
  });

  it("removes what the game added and resets loading so the next load fetches again", () => {
    for (const id of ["demo-game-css", "demoGameHolder", "demoGameOverlays"]) expect(UNLOAD).toContain(id);
    expect(UNLOAD).toContain("/training/app.js");
    expect(UNLOAD).toContain("delete w.__TRAINING_EMBED__");
    expect(UNLOAD).toContain("delete w.__TRAINING_BASE__");
    expect(UNLOAD).toContain("loading = null");
  });
});

describe("the Next window", () => {
  it("is one of the demo windows, filled from the game's own part, not a card floating above them", () => {
    expect(SOURCE).toContain('[data-window="next"]');
    expect(SOURCE).not.toContain("tutorial");
  });
});

describe("the game's own styles", () => {
  for (const sheet of ["embed.css", "styles.css"]) {
    const css = readFileSync(fileURLToPath(new URL(`../../training-engine/public/${sheet}`, import.meta.url)), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
    it(`${sheet}: pressing a control never hides it (Go to stage vanished when it was opened)`, () => {
      const hidden = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter((m) => /:(focus|active|hover)/.test(m[1]) && /opacity:\s*0\s*;|display:\s*none|visibility:\s*hidden|pointer-events:\s*none/.test(m[2]));
      expect(hidden.map((m) => m[1].trim())).toEqual([]);
      expect(css).toMatch(/\.stage-jump:focus-visible\s*\{[^}]*outline: 2px/);
    });
  }
});
