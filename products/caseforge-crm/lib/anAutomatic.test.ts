import { describe, expect, it } from "vitest";
import { hasAutomaticNotes, visibleNotes } from "./anAutomatic";
import type { AttendanceNoteStatus } from "./types";

function note(id: string, kind: AttendanceNoteStatus["kind"], automatic: boolean, state: AttendanceNoteStatus["state"] = "filed"): AttendanceNoteStatus {
  return { draft_id: id, matter_id: "1", state, an_url: null, billing_item_id: null, billing_removed: false, error: null, created_utc: "2026-12-09T10:00:00Z", kind, automatic };
}

const items = [note("a", "perusal", true), note("b", "preparation", true), note("c", "perusal", false), note("d", "call", true), note("e", "preparation", true, "failed")];

describe("hiding the system's perusal and preparation notes", () => {
  it("hides only the automatic ones of the ticked kind", () => {
    expect(visibleNotes(items, true, false).map((i) => i.draft_id)).toEqual(["b", "c", "d", "e"]);
    expect(visibleNotes(items, false, true).map((i) => i.draft_id)).toEqual(["a", "c", "d", "e"]);
    expect(visibleNotes(items, true, true).map((i) => i.draft_id)).toEqual(["c", "d", "e"]);
  });
  it("shows everything when nothing is ticked", () => {
    expect(visibleNotes(items, false, false)).toHaveLength(5);
  });
  it("never hides a note a person typed, or one that failed", () => {
    expect(visibleNotes(items, true, true).map((i) => i.draft_id)).toContain("c");
    expect(visibleNotes(items, true, true).map((i) => i.draft_id)).toContain("e");
  });
  it("offers the tickboxes only when there is an automatic perusal or preparation note", () => {
    expect(hasAutomaticNotes(items)).toBe(true);
    expect(hasAutomaticNotes([note("c", "perusal", false), note("d", "call", true)])).toBe(false);
  });
});
