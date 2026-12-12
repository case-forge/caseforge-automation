import { describe, expect, it } from "vitest";
import { ATTENDANCE_CALLER_LABELS } from "./types";

describe("ATTENDANCE_CALLER_LABELS", () => {
  it("shows the other side as Opponent, since the client may be the respondent", () => {
    expect(ATTENDANCE_CALLER_LABELS.respondent).toBe("Opponent");
  });
});
