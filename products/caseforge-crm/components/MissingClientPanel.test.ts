
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { loggedAsLabel, MissedReferralRow, receivedLabel, type MissedReferral } from "./MissingClientPanel";

const item: MissedReferral = {
  message_id: "m1", name: "Jane Example", subject: "REFERRER - Jane Example", received: "2026-11-26T11:17:04Z",
  has_attachments: true, logged_as: "thin-referral", on_file: [],
};
const noop = () => undefined;
const render = (node: Parameters<typeof renderToStaticMarkup>[0]) => renderToStaticMarkup(node);

describe("a missed referral row", () => {
  it("shows the name, the day it was referred and what the intake made of it, with an unticked box", () => {
    const html = render(createElement(MissedReferralRow, { item, checked: false, onToggle: noop }));
    expect(html).toContain("Jane Example");
    expect(html).toContain("26 Nov 2026");
    expect(html).toContain("no client details");
    expect(html).toContain('type="checkbox"');
    expect(html).not.toContain("checked");
  });
  it("names a client already on file beside the referral, so a duplicate is not made by accident", () => {
    const html = render(createElement(MissedReferralRow, { item: { ...item, on_file: [{ matter_id: "48", name: "Jane Example" }] }, checked: false, onToggle: noop }));
    expect(html).toContain("Already on file: Jane Example (matter 48)");
    expect(html).toContain("different person");
  });
});

describe("the words", () => {
  it("says what the intake did, and nothing for a status it has no words for", () => {
    expect(loggedAsLabel("never read")).toContain("never read");
    expect(loggedAsLabel("extract-failed")).toContain("could not read");
    expect(loggedAsLabel("inserted")).toBe("");
  });
  it("gives no date for a bad timestamp", () => {
    expect(receivedLabel("not a date")).toBe("");
  });
});
