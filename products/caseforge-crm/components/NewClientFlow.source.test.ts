
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const read = (p: string) => readFileSync(join(__dirname, p), "utf8");
const button = read("NewClientButton.tsx");
const pending = read("PendingNewClients.tsx");
const css = read("../app/newclient.css");

describe("Preview and Back", () => {
  it("the by-email form's Back closes a showing preview first, else goes back to the choice", () => {
    expect(button).toContain('onBack={() => (shownPreview ? setPreview(null) : choose("choose"))}');
  });
  it("the by-hand form has no Preview step or preview box, and Enter in it creates", () => {
    expect(button).toContain("withPreview={false}");
    expect(button.split("withPreview={false}").length - 1).toBe(1);
    expect(button).toContain('void send(mode !== "manual")');
    const manual = button.slice(button.indexOf('mode === "manual" ? ('), button.indexOf(") : ("));
    expect(manual).not.toContain("<PreviewBox");
    expect(manual).not.toContain("Preview shows what would be made");
  });
});

describe("the dialog's shape", () => {
  it("is wide only for the by-hand form and only while it is being filled in", () => {
    expect(button).toContain('mode === "manual" && !manualMade ? " new-client-dialog--wide" : ""');
    expect(css).toMatch(/\.new-client-dialog\.new-client-dialog--wide \{\s*width: min\(640px, 100%\);/);
    expect(css).toMatch(/\.new-client-dialog\.new-client-dialog--narrow \{\s*width: min\(320px, 100%\);/);
    expect(css).toMatch(/\.new-client-columns \{[^}]*grid-template-columns: 1fr 1fr;/);
    expect(css).toMatch(/@media \(max-width: 640px\) \{\s*\.new-client-columns \{ grid-template-columns: 1fr; \}/);
  });
  it("is narrow on the first screen, which holds a question and three buttons", () => {
    expect(button).toContain('mode === "choose" && !manualMade && !made ? " new-client-dialog--narrow" : ""');
  });
  it("shows the waiting link on the choice and by-email screens, not in the by-hand or missing-client flows", () => {
    expect(button).toContain('{waiting > 0 && !made && (mode === "choose" || mode === "email") && !manualMade && (');
    expect(button).toContain('<MissingClientPanel onBack={() => choose("choose")} onDone={close} />');
  });
});

describe("the finished screen and the waiting list", () => {
  it("leaves room under the note, with the shared note class untouched", () => {
    expect(button).toContain('<p className="new-client-note new-client-note--spaced">\n                  The client is added to the CRM');
    expect(css).toMatch(/\.new-client-note--spaced \{\s*margin-bottom: var\(--sp-3\);/);
    expect(css).toMatch(/\.new-client-note \{\s*margin: 0;/);
  });
  it("hides the dialog (does not close it) when the list opens, and Back brings it back", () => {
    const open = button.slice(button.indexOf("function openList()"), button.indexOf("function backFromList()"));
    expect(open).toContain("setOpen(false);");
    expect(open).not.toContain("close();");
    const back = button.slice(button.indexOf("function backFromList()"), button.indexOf("function closeList()"));
    expect(back).toContain("setOpen(true);");
    const closing = button.slice(button.indexOf("function closeList()"), button.indexOf("const [addressCheck"));
    expect(closing).toContain("close();");
    expect(button).toContain("onBack={listFromDialog ? backFromList : undefined}");
  });
  it("has Back (flush, left) next to Close (filled, right), and Back only when it was opened from the dialog", () => {
    const row = pending.slice(pending.lastIndexOf('<div className="new-client-actions new-client-actions--split">'));
    expect(row.indexOf("onBack")).toBeGreaterThan(-1);
    expect(row.indexOf("Back")).toBeLessThan(row.indexOf("Close"));
    expect(row).toContain("{onBack && <button");
    expect(row).toContain('className="cf-btn cf-btn--primary" onClick={onClose}>Close');
  });
  it("puts Cancel (flush) before Finish (filled) on a half-made client", () => {
    expect(pending.indexOf("setConfirming(item.pending_id)}>Cancel")).toBeLessThan(pending.indexOf("pending-clients-finish"));
  });
  it("the finished screen's Waiting clients is flush, Done is the filled one", () => {
    expect(button).toContain('className="cf-btn cf-btn--flush dialog-button--quiet" onClick={openList}>Waiting clients');
    expect(button).toContain('className="cf-btn cf-btn--primary" onClick={close}>Done');
  });
});

describe("flush on the left, filled on the right", () => {
  it("is done by the one filled button taking the free space on its left", () => {
    expect(css).toMatch(/\.new-client-actions--split \{\s*justify-content: flex-start;/);
    expect(css).toMatch(/\.new-client-actions--split > \.cf-btn--primary \{\s*margin-left: auto;/);
  });
});
