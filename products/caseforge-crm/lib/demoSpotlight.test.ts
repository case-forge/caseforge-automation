import { describe, expect, it } from "vitest";
import { SPOT_START, spotClicked, spotFor } from "./demoSpotlight";

const closed = { windowsOpen: false, clients: 0 };
const open = { windowsOpen: true, clients: 0 };

describe("the demo's spotlight", () => {
  it("starts on the DEMO button, moves to adding a client once the windows are open, and ends with the first client", () => {
    expect(spotFor(SPOT_START, closed)).toEqual({ step: "demo", lit: true });
    const second = spotFor(spotClicked(SPOT_START, "target"), open);
    expect(second).toEqual({ step: "client", lit: true });
    const over = spotFor(second, { windowsOpen: true, clients: 1 });
    expect(over).toEqual({ step: "done", lit: false });
    expect(spotFor(over, closed)).toBe(over);
    expect(spotClicked(over, "button")).toBe(over);
  });
  it("goes out on a click anywhere, and comes back only for another button", () => {
    const out = spotClicked(SPOT_START, "elsewhere");
    expect(out.lit).toBe(false);
    expect(spotClicked(out, "elsewhere").lit).toBe(false);
    expect(spotClicked(out, "target").lit).toBe(false);
    expect(spotClicked(out, "button").lit).toBe(true);
  });
});
