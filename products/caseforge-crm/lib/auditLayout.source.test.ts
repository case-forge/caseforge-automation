import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = readFileSync(new URL("../app/audittrail.css", import.meta.url), "utf8");

describe("the Folder view's hidden labels", () => {
  it("are held by a positioned ancestor, so they cannot stretch the page", () => {
    expect(css).toMatch(/\.audit-visually-hidden \{\s*position: absolute;/);
    expect(css).toMatch(/\.audit-trail,\s*\.audit-tree-wrap \{ position: relative; \}/);
  });
});
