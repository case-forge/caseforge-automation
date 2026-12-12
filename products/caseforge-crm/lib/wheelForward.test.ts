import { describe, expect, it } from "vitest";
import { canMove, firstPaneToMove, wheelPixels } from "./wheelForward";

const pane = (top: number, clientHeight = 500, scrollHeight = 2000) => ({ top, clientHeight, scrollHeight });
const ROOM = 1500;

describe("canMove", () => {
  it("never moves a pane that does not scroll", () => {
    expect(canMove(pane(0, 500, 500), 10)).toBe(false);
    expect(canMove(pane(0, 500, 504), -10)).toBe(false);
    expect(canMove(pane(0, 500, 504), 10)).toBe(false);
  });
  it("at the top: cannot move up, can move down", () => {
    expect(canMove(pane(0), -10)).toBe(false);
    expect(canMove(pane(0), 10)).toBe(true);
  });
  it("at the bottom: cannot move down, can move up", () => {
    expect(canMove(pane(ROOM), 10)).toBe(false);
    expect(canMove(pane(ROOM), -10)).toBe(true);
  });
  it("moves nothing when deltaY is 0", () => {
    expect(canMove(pane(100), 0)).toBe(false);
  });
});

describe("firstPaneToMove", () => {
  it("skips a pane that cannot move that way", () => {
    expect(firstPaneToMove([pane(ROOM), pane(0)], 10)).toBe(1);
    expect(firstPaneToMove([pane(0), pane(ROOM)], -10)).toBe(1);
  });
  it("returns -1 when none can move", () => {
    expect(firstPaneToMove([pane(ROOM), pane(0, 500, 500)], 10)).toBe(-1);
    expect(firstPaneToMove([], 10)).toBe(-1);
  });
});

describe("wheelPixels", () => {
  it("passes pixels through in mode 0", () => expect(wheelPixels(5, 0, 800)).toBe(5));
  it("multiplies lines by 16 in mode 1", () => expect(wheelPixels(3, 1, 800)).toBe(48));
  it("multiplies pages by page height in mode 2", () => expect(wheelPixels(2, 2, 800)).toBe(1600));
});
