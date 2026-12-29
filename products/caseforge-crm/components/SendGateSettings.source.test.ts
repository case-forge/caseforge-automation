
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { stateNote, toggled, type SafelistView } from "@/lib/sendGateSafelist";
import { SafelistList } from "./SendGateSettings";

const read = (path: string) => readFileSync(fileURLToPath(new URL(path, import.meta.url)), "utf8");

const item = (key: string, over: Record<string, unknown> = {}) => ({
  key, label: `Label ${key}`, tip: `Tip for ${key}.`, trigger: "auto" as const, ticked: false, has_rule: true, live: false, state: "off" as const, ...over,
});
const view: SafelistView = {
  items: [item("a", { ticked: true, live: true, state: "live" }), item("b", { ticked: true, state: "waiting" }), item("c", { ticked: true, has_rule: false, state: "no_rule" }), item("d")],
  audit: [{ at: "11 Dec", who: "a@b.example", summary: "ticked b" }],
};
const draw = (canEdit: boolean, error = "") => renderToStaticMarkup(createElement(SafelistList, { view, canEdit, error, onToggle: () => {} }));

describe("Send gate settings", () => {
  it("is its own developer-only section of the Settings page", () => {
    expect(read("./SettingsPage.tsx")).toContain('{ id: "send-gate", title: "Send Gate", body: <div className="settings-group"><SendGateSettings /></div>, devOnly: true }');
    expect(read("../app/layout.tsx")).toContain('import "./sendgate.css"');
  });
  it("draws a tick box for every kind, each with its tooltip, and says what is waiting", () => {
    const html = draw(true);
    expect(html.match(/type="checkbox"/g)?.length).toBe(4);
    expect(html).toContain('title="Tip for a."');
    expect(html).toContain("Waiting for the gate&#x27;s next deploy");
    expect(html).toContain("has no rule for this yet");
    expect(html).toContain("11 Dec · a@b.example · ticked b");
  });
  it("has a Preview button for every kind and a pane to show it in", () => {
    const html = draw(true);
    expect(html.match(/aria-label="Preview: /g)?.length).toBe(4);
    expect(html).toContain('aria-label="Email preview"');
  });
  it("is read-only for a non-administrator and shows the hub's refusal as an alert", () => {
    expect(draw(false)).toContain("disabled");
    expect(draw(false)).toContain("Only an administrator can change these");
    expect(draw(true, "Not saved")).toMatch(/role="alert"[^>]*>Not saved/);
  });
  it("flips one box and keeps the order", () => {
    expect(toggled(view, "d")).toEqual(["a", "b", "c", "d"]);
    expect(toggled(view, "a")).toEqual(["b", "c"]);
    expect(toggled(view, "nonsense")).toEqual(["a", "b", "c"]);
    expect(stateNote(view.items[0])).toBe("");
  });
});
