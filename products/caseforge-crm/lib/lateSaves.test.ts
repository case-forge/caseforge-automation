
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { keepTyped } from "@/components/ClientRows";
import { answersWithDraft, reviewDraftId } from "./caseReviewDraft";
import type { CaseReviewAnswer } from "./caseReviewTypes";
import { applySavedField, matchKey, refreshedMatch, type ClientMatch } from "./types";
import { withLocalChange, type LazyStored } from "./useLazyFetch";
import { watchLondonDay } from "./useLondonToday";

const read = (path: string) => readFileSync(fileURLToPath(new URL(path, import.meta.url)), "utf8").replace(/\r\n/g, "\n");
const client = (over: Partial<ClientMatch>): ClientMatch => ({ matter_id: 9001, client_name: "Testa Fakename", extra: {}, ...over });

describe("a saved field", () => {
  it("changes only the matter it was saved for", () => {
    const open = client({ matter_id: 9002, phone_primary: "old" });
    expect(applySavedField(open, "9001", "phone_primary", "new")).toBe(open);
    expect(applySavedField(open, "9002", "phone_primary", "new").phone_primary).toBe("new");
    expect(applySavedField(client({ matter_id: null }), "", "phone_primary", "new").phone_primary).toBeUndefined();
  });

  it("carries its matter from the panel to the page, C8 included", () => {
    const panel = read("../components/DetailPanel.tsx");
    expect(panel).toContain('onFieldUpdated?.(field, next ? "1" : "0", matterId);');
    expect(panel).toContain("onFieldUpdated?.(fieldName, newValue, parentId);");
    expect(panel).toContain("c8Failure.matterId === matterId");
    expect(read("../components/Workspace.tsx")).toContain("applySavedField(current, matterId, fieldName, newValue)");
  });
});

describe("a local change to a lazy read", () => {
  const next: LazyStored<{ flags: string[] }> = { url: "/flags?matter_id=9002", data: { flags: ["b"] }, failed: false };
  const change = () => ({ flags: ["a"] });

  it("made for the previous client leaves the next client's answer on screen", () => {
    expect(withLocalChange(next, "/flags?matter_id=9001", "/flags?matter_id=9002", change)).toBe(next);
  });

  it("made for the client on screen is shown", () => {
    expect(withLocalChange(next, next.url, next.url, change).data).toEqual({ flags: ["a"] });
  });

  it("the change history of a client that has been left never reaches the next one's Notes", () => {
    expect(read("../components/ClientEdits.tsx")).toContain("if (latestLoad.current === id && mounted.current) {");
  });
});

describe("which client a row is", () => {
  it("a client with no matter keeps the same key at any place, and another at that place has another key", () => {
    const one = client({ matter_id: null, client_name: "Testa Fakename" });
    const two = client({ matter_id: null, client_name: "Anna Alphatest" });
    expect(matchKey(one, 0)).toBe(matchKey(one, 5));
    expect(matchKey(one, 0)).not.toBe(matchKey(two, 0));
    expect(matchKey(client({}), 3)).toBe("9001");
  });
});

describe("Recently viewed", () => {
  it("takes the record's details and keeps why the client matched", () => {
    const stored = client({ phone_primary: "old", matched_party_summary: "Peter Respondenttest", extra: { kept: 1, c8: "0" } });
    const fresh = client({ matter_id: "9001", phone_primary: null, matched_party_summary: null, extra: { c8: "1" } });
    expect(refreshedMatch(stored, fresh)).toMatchObject({ phone_primary: null, matched_party_summary: "Peter Respondenttest", extra: { kept: 1, c8: "1" } });
    expect(refreshedMatch(stored, client({ matter_id: 9002 }))).toBe(stored);
  });
});

describe("a partly failed Apply on parties and children", () => {
  it("keeps what is typed and not saved when the rows are read again", () => {
    const fresh = { name_first: "Peter", phone_primary: "stored since" };
    expect(keepTyped(fresh, { name_first: "Paul", phone_primary: "" }, { name_first: "Peter", phone_primary: "" })).toEqual({ name_first: "Paul", phone_primary: "stored since" });
    expect(keepTyped(fresh, undefined, undefined)).toBe(fresh);
  });

  it("never sends again an add or a remove that went through", () => {
    const rows = read("../components/ClientRows.tsx");
    expect(rows).toContain("removedDone.current.add(id);");
    expect(rows).toContain("if (removedDone.current.has(id)) continue;");
    expect(rows).toMatch(/"Could not add that"\);\s*setAdds\(\(prev\) => prev\.filter\(\(a\) => a\.key !== key\)\);/);
  });
});

describe("the Review tab's unsaved answers", () => {
  const yes: CaseReviewAnswer = { value: "yes", text: "", initials: "", date: "", source: "" } as CaseReviewAnswer;
  const no = { ...yes, value: "no" } as CaseReviewAnswer;

  it("come back over the stored answers, and a draft that changes nothing is dropped", () => {
    expect(answersWithDraft({ a: yes, b: yes }, { b: no })).toEqual({ a: yes, b: no });
    expect(answersWithDraft({ a: yes }, { a: { ...yes } })).toBeNull();
    expect(answersWithDraft({ a: yes }, {})).toBeNull();
  });

  it("are kept per saved review, and in one place while the review is new", () => {
    const versions = [{ review_date: "2026-12-01" }] as never;
    expect(reviewDraftId({ review_date: "2026-12-01", versions })).toBe("case-review:2026-12-01");
    expect(reviewDraftId({ review_date: "2026-12-29", versions })).toBe("case-review:new");
    expect(reviewDraftId({ review_date: "2026-12-30", versions })).toBe("case-review:new");
  });

  it("are asked about before leaving the client or the tab", () => {
    const tab = read("../components/CaseReviewTab.tsx");
    expect(tab).toContain("useReportUnsaved(\n    UNSAVED_ID,");
    expect(tab).toContain("data-unsaved-source={UNSAVED_ID}");
  });
});

describe("dates and times", () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());

  it("a form left open past midnight in London moves on to the new day", () => {
    vi.setSystemTime(new Date("2026-07-01T22:59:30Z"));
    const days: string[] = [];
    const heard: Record<string, () => void> = {};
    const stop = watchLondonDay((d) => days.push(d), { addEventListener: (name: string, fn: () => void) => { heard[name] = fn; }, removeEventListener: (name: string) => { delete heard[name]; } } as never);
    vi.advanceTimersByTime(60_000);
    expect(days).toEqual(["2026-07-02"]);
    heard.visibilitychange();
    expect(days).toHaveLength(2);
    stop();
    vi.advanceTimersByTime(180_000);
    expect(days).toHaveLength(2);
    expect(heard).toEqual({});
  });

  it("every date and time on these screens is London's, whatever the browser is set to", () => {
    for (const file of ["RecentAttendanceNotes", "HearingDrawer", "LeadsSection", "UpdateBanner"]) {
      const calls = read(`../components/${file}.tsx`).match(/toLocale(?:Date|Time)?String\("en-GB"[^)]*\)/g) ?? [];
      expect(calls.length, file).toBeGreaterThan(0);
      for (const call of calls) expect(call, file).toContain('timeZone: "Europe/London"');
    }
  });
});
