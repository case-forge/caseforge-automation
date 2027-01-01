
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { HEADER_HELP_STEPS, HELP_STEPS } from "@/lib/helpTour";
import { AppDrawer } from "./AppDrawer";

const html = renderToStaticMarkup(createElement(AppDrawer));

const lines = [...html.matchAll(/<(a|button)[^>]*app-drawer-quick-list-item[^>]*>(.*?)<\/\1>/g)].map((m) =>
  m[2].replace(/<[^>]*>/g, "").replace(/&amp;/g, "&").trim(),
);

describe.each([["demo", HELP_STEPS], ["header", HEADER_HELP_STEPS]])("the %s tour's menu steps", (_name, steps) => {

  const menu = steps.filter((s) => s.title.startsWith("Menu: ") && s.title !== "Menu: Home");

  it("has one step for each line of the menu, in the same order", () => {
    expect(lines.length).toBeGreaterThan(15);
    const stepFor = (line: string) => menu.find((s) => line.toLowerCase().startsWith(s.title.replace("Menu: ", "").toLowerCase()));
    expect(lines.map((line) => stepFor(line)?.title ?? `no step for ${line}`)).toEqual(menu.map((s) => s.title));
  });

  it("finds each line by the words it starts with", () => {
    for (const step of menu.filter((s) => s.withText)) {
      expect(lines.some((line) => line.toLowerCase().startsWith(step.withText!.toLowerCase())), step.title).toBe(true);
    }
  });
});
