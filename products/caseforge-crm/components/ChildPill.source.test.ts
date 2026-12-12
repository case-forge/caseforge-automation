
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { CHILD_FLAG, CHILD_PILL, FLAG_FIELDS, PILL_FLAGS, PILL_TIPS } from "@/lib/types";

const read = (p: string) => readFileSync(join(__dirname, p), "utf8");

describe("the CHILD pill", () => {
  it("is one pill labelled CHILD with a tooltip, and is not a tick, a stored flag or a pill in the status run", () => {
    expect(CHILD_PILL).toEqual({ name: "child", label: "CHILD" });
    expect(PILL_TIPS[CHILD_FLAG]).toContain("under 18");
    expect(PILL_FLAGS.map((f) => f.name)).not.toContain(CHILD_FLAG);
    expect(FLAG_FIELDS.map((f) => f.name)).not.toContain(CHILD_FLAG);
    expect(FLAG_FIELDS.map((f) => f.name)).not.toContain("child_at_start");
    expect(PILL_FLAGS.map((f) => f.name)).not.toContain("under_18");
  });

  it("is drawn straight after C8 in the result card and in the detail title", () => {
    const card = read("ResultsList.tsx");
    const title = read("DetailPanel.tsx");
    const cardC8 = card.indexOf('className="result-card-c8"');
    const cardChild = card.indexOf("flag={CHILD_PILL}");
    expect(cardC8).toBeGreaterThan(-1);
    expect(cardChild).toBeGreaterThan(cardC8);
    expect(card.slice(cardC8, cardChild)).not.toContain("result-card-concluded");
    const titleC8 = title.indexOf('className="detail-title-c8"');
    const titleChild = title.indexOf("flag={CHILD_PILL}");
    expect(titleC8).toBeGreaterThan(-1);
    expect(titleChild).toBeGreaterThan(titleC8);
    expect(title.slice(titleC8, titleChild)).not.toContain("detail-title-order");
    expect(title.slice(titleC8, titleChild)).not.toContain("detail-title-concluded");
  });
});
