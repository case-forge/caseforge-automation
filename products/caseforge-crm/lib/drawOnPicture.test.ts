import { describe, expect, it } from "vitest";
import { pointOn, withMarks } from "./drawOnPicture";

describe("drawing on a bug report's picture", () => {
  const box = { left: 100, top: 50, width: 200, height: 100 };
  it("records a point as a fraction of the picture, so it lands in the same place at any size", () => {
    expect(pointOn(box, 200, 100)).toEqual([0.5, 0.5]);
  });
  it("keeps a stroke that runs off the edge on the picture", () => {
    expect(pointOn(box, 900, 0)).toEqual([1, 0]);
    expect(pointOn({ ...box, width: 0 }, 200, 100)).toEqual([0, 0.5]);
  });
  it("sends the picture untouched when nothing was drawn", async () => {
    expect(await withMarks("data:image/png;base64,aGk=", [])).toBe("data:image/png;base64,aGk=");
  });
});
