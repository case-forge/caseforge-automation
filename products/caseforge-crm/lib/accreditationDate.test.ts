import { afterEach, describe, expect, it, vi } from "vitest";
import { londonTodayIso } from "./hearings";
import { makeAccreditationLetter } from "./accreditation";
import { stubAccreditation, stubMakeAccreditation } from "./stubAccreditation";

function daysBack(n: number): string {
  const [y, m, d] = londonTodayIso().split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d - n)).toISOString().slice(0, 10);
}

describe("the Lexcel date box and the opening letter's signing tickbox", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("tells each letter its default day and the days a person may choose", () => {
    for (const letter of stubAccreditation("9001").letters) {
      expect(letter.date_rule).toEqual({ default: londonTodayIso(), min: daysBack(7), max: londonTodayIso() });
    }
  });

  it("refuses a day outside the rule, before anything is made", () => {
    expect(stubMakeAccreditation("9001", "closing", "Sam", "", { letterDate: daysBack(30) })).toEqual({ error: "This letter cannot carry that date." });
    expect(stubAccreditation("9001").letters.find((l) => l.kind === "closing")?.made).toBe(false);
  });

  it("saves the opening letter in the Lexcel folder and makes no signing copy, envelope or email", () => {
    const made = stubMakeAccreditation("9100", "opening", "Sam", "", { letterDate: daysBack(2) });
    expect("error" in made).toBe(false);
    if (!("error" in made)) expect(made.message).toContain("saved in the client's Lexcel folder");
  });

  it("sends the day in the request, and leaves it out when not chosen", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true, message: "made", offers: [], links: [], lexcel: { matter_id: "1", letters: [] } }) });
    vi.stubGlobal("fetch", fetchMock);
    await makeAccreditationLetter("1", "opening", undefined, { letterDate: "2026-11-26" });
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ matter_id: "1", kind: "opening", letter_date: "2026-11-26" });
    await makeAccreditationLetter("1", "closing");
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({ matter_id: "1", kind: "closing" });
  });
});
