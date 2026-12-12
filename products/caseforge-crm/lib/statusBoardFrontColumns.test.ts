import { describe, expect, it } from "vitest";
import { COMPACT_COLUMNS } from "./boardCompact";
import { BOARD_COLUMNS } from "./statusBoardColumns";
import { fullIdFor, isShown, parseChoices, serialiseChoices, setShown, visibleFrontColumns } from "./statusBoardFrontColumns";

const keys = COMPACT_COLUMNS.map((c) => c.key);
const shownKeys = (choices = {}) => visibleFrontColumns(COMPACT_COLUMNS, choices).map((c) => c.key);

describe("front-page status board columns", () => {
  it("starts with the columns the front board has always had, and none of the others", () => {
    expect(shownKeys()).toEqual(keys);
    expect(parseChoices(null)).toEqual({});
    expect(parseChoices("not json")).toEqual({});
    expect(parseChoices("[1,2]")).toEqual({});
    expect(shownKeys(parseChoices("not json"))).toEqual(keys);
  });

  it("hides an unticked column and shows it again when ticked", () => {
    const off = setShown({}, "service_requested", false);
    expect(shownKeys(off)).not.toContain("service_requested");
    expect(shownKeys(setShown(off, "service_requested", true))).toEqual(keys);
  });

  it("adds a column the front board never had when it is ticked, in the full board's order", () => {
    const keysWithLoa = shownKeys(setShown({}, "loa", true));
    expect(keysWithLoa).toContain("loa");
    expect(keysWithLoa.indexOf("loa")).toBe(keysWithLoa.indexOf("contacted") + 1);
    const labels = visibleFrontColumns(COMPACT_COLUMNS, setShown({}, "laa_interim", true)).map((c) => c.label);
    expect(labels).toContain("LAA Interim Cert");
  });

  it("maps the front board's Referred column to the full board's Joined id", () => {
    expect(fullIdFor("referred")).toBe("joined");
    expect(shownKeys({ joined: false })).not.toContain("referred");
  });

  it("round-trips through storage", () => {
    expect(parseChoices(serialiseChoices({ ws: false, loa: true }))).toEqual({ ws: false, loa: true });
  });

  it("every full-board column has a tick state, and every front column matches a full-board column", () => {
    const full = BOARD_COLUMNS.map((c) => c.id);
    for (const k of keys) expect(full).toContain(fullIdFor(k));
    expect(full.filter((id) => isShown({}, id, keys))).toHaveLength(keys.length);
  });
});
