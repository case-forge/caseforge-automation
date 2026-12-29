import { describe, expect, it } from "vitest";
import { previewPage, type EmailPreview } from "./sendGatePreview";

const email: EmailPreview = { key: "k", label: "L", found: true, made: "2026-12-01T09:30:00Z", sent: true, subject: "<b>Hi</b>", to: ["a@example.test"], attachments: [], html: "<p>Dear A</p>", sample: false, version: "real", versions: [{ id: "0", label: "First" }, { id: "real", label: "Last real one" }] };

describe("the send gate's preview page", () => {
  it("shows the email as it is, with the subject as plain text", () => {
    const page = previewPage(email);
    expect(page).toContain("<p>Dear A</p>");
    expect(page).toContain("&lt;b&gt;Hi&lt;/b&gt;");
    expect(page).toContain("1 December 2026");
  });
  it("says whether it was sent or is still a draft", () => {
    expect(previewPage(email)).toContain("<th>Sent</th>");
    expect(previewPage({ ...email, sent: false })).toContain("<th>Drafted, not sent</th>");
  });
  it("shows today's wording first and links to the others in the same pane", () => {
    const page = previewPage({ ...email, sample: true, version: "0" });
    expect(page).toContain("As it goes out now, for a made-up client");
    expect(page).toContain("<b>First</b>");
    expect(page).toContain('<a target="_self" href="?key=k&amp;version=real">Last real one</a>');
  });
  it("says so plainly when there is none, or it could not be read", () => {
    expect(previewPage({ ...email, found: false })).toContain("no email of this kind");
    expect(previewPage(null)).toContain("could not be read");
  });
});
