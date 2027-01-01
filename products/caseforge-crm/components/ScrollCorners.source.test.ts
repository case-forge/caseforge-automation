import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const APP = fileURLToPath(new URL("../app", import.meta.url));
const sheets = readdirSync(APP).filter((f) => f.endsWith(".css")).map((f) => readFileSync(`${APP}/${f}`, "utf8").replace(/\/\*[\s\S]*?\*\//g, ""));
const rules = sheets.flatMap((css) => [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({ selector: m[1].replace(/\s+/g, " ").trim(), body: m[2] })));

const EXEMPT: Record<string, string> = {
  html: "the browser window's own bar",
  ".demo-window-body": "its window is rounded and cuts it",
  ".demo-scroll": "its window is rounded and cuts it",
  ".board-col-body": "hidden overflow in the game's board",
  ".new-client-backdrop": "covers the whole screen",
  ".teasers-tabs": "scrolls on a phone only, joined to the panel under it",
};

describe("scroll bars follow a rounded corner", () => {
  const cut = rules.filter((r) => /clip-path:\s*shape\(/.test(r.body)).map((r) => r.selector).join(" ");
  const last = (selector: string) => selector.trim().split(/[\s>]+/).pop()!.replace(/^.*(?=\.)/, "");
  const scrollers = new Set(
    rules.filter((r) => /overflow(-[xy])?:\s*[^;]*\b(auto|scroll)\b/.test(r.body)).flatMap((r) => r.selector.split(/,(?![^(]*\))/)).map((s) => (/^\s*html/.test(s) ? "html" : last(s))),
  );
  it("finds the scrolling boxes", () => expect(scrollers.size).toBeGreaterThan(35));
  it("cuts every one, or says why not", () => {
    const missed = [...scrollers].filter((s) => !(s in EXEMPT) && !new RegExp(`${s.replace(/[.]/g, "\\.")}(?![\\w-])`).test(cut));
    expect(missed).toEqual([]);
  });
  it("lets go of a box while a dialog is open inside it, so the dialog is not held under the header", () => {
    for (const r of rules.filter((x) => /clip-path:\s*shape\(/.test(x.body))) expect(r.selector).toContain(":not(:has(.new-client-backdrop, .board-confirm-backdrop, .fw))");
  });
});
