
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const code = readFileSync(join(__dirname, "Workspace.tsx"), "utf8");
const goHome = code.slice(code.indexOf("function goHome()"), code.indexOf("function goHome()") + 1400);

describe("the Home button", () => {
  it("refreshes and scrolls to the top when already on the Today screen with nothing open", () => {
    expect(goHome).toContain('view === "search" && !query && listSource === null && selectedMatch === null && selectedKey === null');
    expect(goHome).toContain("void refreshAll();");
    expect(goHome).toContain("pageRef.current?.scrollTo({ top: 0");
    expect(goHome.indexOf("confirmLeaveUnsaved()")).toBeLessThan(goHome.indexOf("void refreshAll();"));
  });
  it("still resets the view otherwise", () => {
    expect(goHome).toContain("setView(\"search\");");
    expect(goHome).toContain("resetTabMemory();");
  });
});
