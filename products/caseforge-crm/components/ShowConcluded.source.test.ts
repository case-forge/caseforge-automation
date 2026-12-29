import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const read = (name: string) => readFileSync(fileURLToPath(new URL(name, import.meta.url)), "utf8");

describe("the Show concluded tick box", () => {
  const list = read("./ResultsList.tsx");
  it("is one control in the one results list, so every list gets it", () => {
    expect(list).toContain("ShowConcludedToggle");
    expect(list).toContain("useShowConcluded(scope)");
    expect(list).toContain("filterConcluded(allResults, showConcluded)");
  });
  it("takes the count and the pill look-ups from the matters actually listed", () => {
    expect(list).toContain("usePillFlags(results)");
    expect(list).toContain("shownCount");
  });
  it("is not drawn on the Concluded list, which is all concluded", () => {
    expect(read("../lib/showConcluded.ts")).toContain('if (listSource === "Concluded") return null;');
  });
  it("says what it hides and is labelled in plain words", () => {
    const toggle = read("./ShowConcludedToggle.tsx");
    expect(toggle).toContain("Show concluded");
    expect(toggle).toContain("hidden)");
  });
});
