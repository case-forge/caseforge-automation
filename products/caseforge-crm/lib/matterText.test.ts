import { describe, expect, it } from "vitest";
import { matterTextOf } from "@/lib/matterText";

describe("the Matter box text in Basics", () => {
  it("lists the order ticks by full name, then the other matters by full name", () => {
    expect(matterTextOf(["NMO", "CAO"], "", { cat_care_proceedings: true })).toBe("Non-Molestation Order, Child Arrangements Order, Care Proceedings");
  });

  it("says Care Proceedings, not PLO, for a client with no order ticks and no wording", () => {
    expect(matterTextOf([], "", { cat_care_proceedings: true })).toBe("Care Proceedings");
  });

  it("does not say a matter twice when the recorded wording already does", () => {
    expect(matterTextOf([], "Care Proceedings", { cat_care_proceedings: true })).toBe("Care Proceedings");
    expect(matterTextOf([], "Immigration", { cat_immigration: true })).toBe("Immigration");
  });

  it("never lists NMO-CAO: the five ticks already say it", () => {
    expect(matterTextOf(["NMO"], "", { cat_nmo_cao: true })).toBe("Non-Molestation Order");
    expect(matterTextOf([], "", { cat_nmo_cao: true })).toBe("");
  });

  it("is empty for no tags, no wording and no matter flags, and falls back to the recorded wording", () => {
    expect(matterTextOf([], null, {})).toBe("");
    expect(matterTextOf([], "Some old wording", undefined)).toBe("Some old wording");
  });
});
