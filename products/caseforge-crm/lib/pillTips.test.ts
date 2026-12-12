import { describe, expect, it } from "vitest";
import { ORDER_TYPE_LABELS, PILL_FLAGS, PILL_TIPS } from "./types";

describe("pill tooltips", () => {
  it("gives every pill a tooltip that says more than the pill does", () => {
    for (const { name, label } of PILL_FLAGS) {
      expect(PILL_TIPS[name], name).toBeTruthy();
      expect(PILL_TIPS[name].toLowerCase(), name).not.toBe(label.toLowerCase());
    }
    for (const [code, tip] of Object.entries(ORDER_TYPE_LABELS)) expect(tip).not.toBe(code);
  });
});
