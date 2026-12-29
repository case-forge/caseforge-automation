import { describe, expect, it } from "vitest";
import { CRM_UNREACHABLE_TEXT, GAME_DOWN_TEXT, networkMessage, statusMessage } from "./demoLoadError";

describe("demo load errors", () => {
  it("says the game's server is down on a 502, which is what the /training/ forward answers", () => {
    expect(statusMessage(502)).toBe(GAME_DOWN_TEXT);
  });
  it("gives the status for any other failure", () => {
    expect(statusMessage(404)).toBe("Game error 404.");
  });
  it("blames the CRM connection, not the game, when fetch itself rejected", () => {
    expect(networkMessage()).toBe(CRM_UNREACHABLE_TEXT);
    expect(CRM_UNREACHABLE_TEXT).not.toMatch(/Failed to fetch/);
  });
});
