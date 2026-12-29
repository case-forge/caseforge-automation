
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const read = (p: string) => readFileSync(join(__dirname, p), "utf8");

describe("the footer never pops up", () => {
  it("hides the footer under the page on every view, and keeps it mounted", () => {
    const code = read("./Workspace.tsx");
    expect(code).toContain('data-no-footer=""');
    expect(code).toContain("<AppFooter />");
    expect(read("../app/globals.css")).toMatch(/\.app-shell\[data-no-footer\] > \.app-footer \{ display: none; \}/);
  });
  it("the Today board ends with an inline footer, pushed to the bottom of a short page", () => {
    const code = read("./Workspace.tsx");
    expect(code).toContain("<AppFooter inline />");
    expect(code.indexOf("<TodayBoard")).toBeLessThan(code.indexOf("<AppFooter inline />"));
    expect(read("../app/globals.css")).toMatch(/\.app-footer-inline \{ margin-top: auto;/);
    expect(read("./Shell.tsx")).toContain('inline ? "app-footer app-footer-inline" : "app-footer"');
  });
  it("the client record's pane ends with one too, whether or not a client is open, and it never makes a short record scroll", () => {
    const code = read("./DetailPanel.tsx");
    expect(code.match(/<AppFooter inline \/>/g)?.length).toBe(2);
    expect(read("../app/globals.css")).toMatch(/\.detail-pane > \.app-footer-inline \{ flex: none; \}/);
  });
  it("the calendar draws no footer of its own", () => {
    expect(read("./CalendarView.tsx")).not.toContain("AppFooter");
  });
});
