import { describe, expect, it } from "vitest";
import { CONCLUDED_DEFAULTS, concludedScope, filterConcluded, isConcluded, parseShow } from "./showConcluded";
import type { ClientMatch } from "./types";

const row = (matter_id: string, closed_at: string | null = null, extra: Record<string, unknown> = {}): ClientMatch =>
  ({ matter_id, client_name: `Client ${matter_id}`, closed_at, extra }) as unknown as ClientMatch;

describe("which choice governs a list", () => {
  it("search results have their own, every other list shares one, and the Concluded list has none", () => {
    expect(concludedScope(null)).toBe("search");
    expect(concludedScope("")).toBe("search");
    for (const label of ["To check", "Flagged", "Starred", "Recently viewed", "Waiting on the client"]) {
      expect(concludedScope(label)).toBe("lists");
    }
    expect(concludedScope("Concluded")).toBeNull();
  });
  it("hides concluded on the work lists and shows it in a search, as before", () => {
    expect(CONCLUDED_DEFAULTS).toEqual({ lists: false, search: true });
  });
});

describe("what is stored", () => {
  it("only the words 1 and 0 count; anything else is the default for that scope", () => {
    expect(parseShow("1", "lists")).toBe(true);
    expect(parseShow("0", "search")).toBe(false);
    expect(parseShow(null, "lists")).toBe(false);
    expect(parseShow("yes", "lists")).toBe(false);
    expect(parseShow("", "search")).toBe(true);
  });
});

describe("filtering", () => {
  const open = row("1");
  const closed = row("2", "2026-01-15");
  it("uses the marker the cards use: a closure date", () => {
    expect(isConcluded(open)).toBe(false);
    expect(isConcluded(closed)).toBe(true);
  });
  it("keeps everything when concluded is shown, and drops only the concluded when it is hidden", () => {
    expect(filterConcluded([open, closed], true)).toEqual([open, closed]);
    expect(filterConcluded([open, closed], false)).toEqual([open]);
  });
  it("a list of only concluded matters filters to empty, never to an error", () => {
    expect(filterConcluded([closed], false)).toEqual([]);
  });
});
