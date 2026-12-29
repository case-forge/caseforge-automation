import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = readFileSync(new URL("../app/portal.css", import.meta.url), "utf8");

describe("the Portal tab's page navigation styles", () => {
  it("puts the wide-panel rule after the base rules it overrides, so the bar really hides beside the list", () => {
    const base = css.indexOf(".ptl-pagebar { display: grid");
    const wide = css.indexOf("@container (min-width: 46rem)");
    expect(base).toBeGreaterThan(-1);
    expect(wide).toBeGreaterThan(base);
    expect(css.slice(wide)).toContain(".ptl-pagebar { display: none; }");
    expect(css.slice(wide)).toContain(".ptl-sidelist { display: flex; }");
  });
});
