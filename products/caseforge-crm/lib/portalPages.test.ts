import { describe, expect, it } from "vitest";
import sample from "./stubPortalPages.json";
import { caseDashed, caseDigits, chooseStart, stepKey } from "./portalPages";
import type { PortalPages } from "./portalPages";

describe("portal case number", () => {
  it("accepts the portal's spacing or bare digits, and nothing else", () => {
    expect(caseDigits("1796-7686-7995-8627")).toBe("1796768679958627");
    expect(caseDigits(" 1796768679958627 ")).toBe("1796768679958627");
    expect(caseDigits("1796-7686-7995")).toBe("");
    expect(caseDigits("")).toBe("");
  });
  it("writes the digits in the portal's dashed form", () => {
    expect(caseDashed("1796768679958627")).toBe("1796-7686-7995-8627");
  });
});

describe("the invented sample stub", () => {
  const data = sample as unknown as PortalPages;
  it("holds both routes, and every copy button has a value behind it", () => {
    expect(data.routes.map((r) => r.id)).toEqual(["c100", "fl401"]);
    for (const route of data.routes) {
      for (const page of route.pages) {
        for (const field of page.fields) {
          if (field.kind === "text" || field.kind === "textarea" || field.kind === "select") expect(field.copy).toBe(field.value !== "");
          if (field.kind === "date") expect(field.copy).toBe(Object.values(field.parts).some(Boolean));
          if (field.kind === "radio" || field.kind === "checkbox") expect(field.copy).toBe(false);
        }
      }
    }
  });
  it("holds no real client: the sample is marked invented", () => {
    expect(data.client_name).toContain("invented");
  });
});

describe("stepping between pages", () => {
  const keys = ["tasks", "a", "b"];
  it("moves one page either way and stops at the ends", () => {
    expect(stepKey(keys, "a", 1)).toBe("b");
    expect(stepKey(keys, "a", -1)).toBe("tasks");
    expect(stepKey(keys, "b", 1)).toBe("");
    expect(stepKey(keys, "tasks", -1)).toBe("");
  });
  it("gives nothing for a page that is not listed", () => {
    expect(stepKey(keys, "zzz", 1)).toBe("");
  });
});

describe("where the tab opens", () => {
  const routes = [
    { id: "c100", tasks: [{}], pages: [{ key: "a" }, { key: "b" }] },
    { id: "fl401", pages: [{ key: "x" }, { key: "y" }] },
  ];
  it("goes back to the saved application and page", () => {
    expect(chooseStart(routes, { routeId: "fl401", pageKey: "y" }, "tasks")).toEqual({ routeId: "fl401", pageKey: "y" });
    expect(chooseStart(routes, { routeId: "c100", pageKey: "tasks" }, "tasks")).toEqual({ routeId: "c100", pageKey: "tasks" });
  });
  it("starts at the first application when nothing is saved, or the saved page is gone", () => {
    expect(chooseStart(routes, null, "tasks")).toEqual({ routeId: "c100", pageKey: "tasks" });
    expect(chooseStart(routes, { routeId: "fl401", pageKey: "gone" }, "tasks")).toEqual({ routeId: "c100", pageKey: "tasks" });
    expect(chooseStart(routes, { routeId: "other", pageKey: "x" }, "tasks")).toEqual({ routeId: "c100", pageKey: "tasks" });
  });
  it("is empty for a matter with no application", () => {
    expect(chooseStart([], null, "tasks")).toEqual({ routeId: "", pageKey: "" });
  });
});
