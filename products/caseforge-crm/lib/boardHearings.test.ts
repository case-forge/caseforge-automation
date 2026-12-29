import { describe, expect, it } from "vitest";
import { HEARING_COLUMNS, HEARING_KEYS, chosenHearing, hearingCell, hearingDay, hearingRows } from "./boardHearings";
import { stubBoardHearings } from "./stubBoardHearings";

describe("Status Board, Hearings view", () => {
  it("has the six columns in order, named as the Stages view names service", () => {
    expect(HEARING_COLUMNS.map((c) => c.label)).toEqual(["Client Informed", "Service Requested", "Served", "Counsel Booked", "Bundle Sent", "Brief Sent"]);
    expect(HEARING_COLUMNS.map((c) => c.key)).toEqual([...HEARING_KEYS]);
  });
  it("writes a cell as the day, Yes for counsel with no known day, and nothing for nothing", () => {
    expect(hearingCell("2026-11-06T10:15:00Z")).toBe("06 Nov (Fri)");
    expect(hearingCell("yes")).toBe("Yes");
    expect(hearingCell("")).toBe("");
  });
  it("adds the year only to a hearing in another year", () => {
    const now = new Date("2026-12-02T12:00:00Z");
    expect(hearingDay("2026-12-08", now)).toBe("08 Dec (Tue)");
    expect(hearingDay("2027-01-04", now)).toBe("04 Jan (Mon) 2027");
  });
  it("keeps one row per client, soonest next hearing first, with that client's hearings in date order", () => {
    const rows = hearingRows(stubBoardHearings().items);
    expect(rows.map((r) => r.matter_id)).toEqual(["9001", "9002", "9003", "9004"]);
    expect(rows[0].hearings.map((h) => h.hearing_id)).toEqual([1, 5]);
  });
  it("shows the next hearing until another is chosen, and again once the chosen one has gone", () => {
    const row = hearingRows(stubBoardHearings().items)[0];
    expect(chosenHearing(row, undefined).hearing_id).toBe(1);
    expect(chosenHearing(row, 5).hearing_id).toBe(5);
    expect(chosenHearing(row, 999).hearing_id).toBe(1);
  });
  it("sorts by name either way", () => {
    const rows = hearingRows(stubBoardHearings().items, { by: "client", dir: "desc" });
    expect(rows.map((r) => r.client_name)).toEqual(["Third Stubperson", "Stub Testperson", "Stub Samename", "Second Stubperson"]);
  });
});
