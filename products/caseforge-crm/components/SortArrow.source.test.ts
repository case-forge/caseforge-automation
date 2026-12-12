import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const read = (p: string) => readFileSync(new URL(p, import.meta.url), "utf8");

describe("one sort arrow for every table (owner, 2026-12-09)", () => {
  const header = read("./SortHeader.tsx");

  it("draws an arrow only on the sorted heading", () => {
    expect(header).toContain("if (!dir) return null;");
    expect(header).not.toContain("IconArrowUpDown");
    expect(header).toContain("\\u25B2");
    expect(header).toContain("\\u25BC");
    expect(header).not.toContain("<svg");
  });

  it("is the one arrow the status board, its hearings view and the front page board draw (a character kept in the text, so a wrapped heading keeps it on its last word)", () => {
    for (const file of ["./BoardHearings.tsx", "../app/status-board/page.tsx", "./StatusBoardCompact.tsx"]) {
      const source = read(file);
      expect(source).toContain("<SortArrow");
      expect(source).not.toMatch(/[▲▼]/);
    }
  });
});
