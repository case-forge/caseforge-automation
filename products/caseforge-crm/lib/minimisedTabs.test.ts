import { describe, expect, it } from "vitest";
import { addTab, flightVector, removeTab } from "./minimisedTabs";

describe("the row of minimised windows", () => {
  it("adds a window last, and only refreshes the title of one already there", () => {
    const tabs = addTab(addTab([], "a", "Alpha", 1), "b", "Beta", 2);
    expect(tabs.map((t) => t.id)).toEqual(["a", "b"]);
    const again = addTab(tabs, "a", "Alpha 2", 9);
    expect(again).toHaveLength(2);
    expect(again[0]).toMatchObject({ title: "Alpha 2", seq: 1 });
  });
  it("removes one, and changes nothing for a window that is not there", () => {
    const tabs = addTab(addTab([], "a", "A", 1), "b", "B", 2);
    expect(removeTab(tabs, "b").map((t) => t.id)).toEqual(["a"]);
    expect(removeTab(tabs, "zzz")).toBe(tabs);
  });
  it("a window flies down and left to the row, whatever the screen's height", () => {
    for (const height of [600, 1000]) {
      const to = flightVector({ x: 900, y: 300 }, height);
      expect(900 + to.x).toBe(80);
      expect(300 + to.y).toBe(height - 24);
    }
  });
});
