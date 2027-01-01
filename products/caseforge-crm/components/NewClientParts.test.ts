
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { BLANK_MANUAL_EXTRAS, ManualFields, NewClientChoice, PhoneField, PreviewCreateActions } from "./NewClientParts";

const noop = () => undefined;
const render = (node: Parameters<typeof renderToStaticMarkup>[0]) => renderToStaticMarkup(node);

describe("the first choice", () => {
  const html = render(createElement(NewClientChoice, { onEmail: noop, onManual: noop, onMissing: noop, onCancel: noop }));
  it("offers adding by email, manually and a missing client, and nothing else to fill in", () => {
    expect(html).toContain("Add client by email");
    expect(html).toContain("Add client manually");
    expect(html).toContain("Add missing client");
    expect(html).not.toContain("<input");
  });
});

describe("the demo's own clients", () => {
  it("are added from the Demo window, not from New client", () => {
    const html = render(createElement(NewClientChoice, { onEmail: noop, onManual: noop, onMissing: noop, onCancel: noop }));
    expect(html).not.toMatch(/demo|referral \(/i);
    const game = readFileSync(fileURLToPath(new URL("../../training-engine/public/index.html", import.meta.url)), "utf8");
    const box = game.slice(game.indexOf('data-window="demo"'), game.indexOf("</header>"));
    for (const text of ["New auto client", "New manual client", 'id="checklist"', 'id="stageJumpMenu"']) expect(box).toContain(text);
  });
});

describe("the telephone field", () => {
  it("is always visible, with no reveal button", () => {
    const html = render(createElement(PhoneField, { value: "", onChange: noop }));
    expect(html).toContain('type="tel"');
    expect(html).toContain("Phone number");
    expect(html).not.toContain("optional");
    expect(html).not.toContain("Add phone number");
  });
  it("has no note for a good or blank number and shows the error for a bad one", () => {
    expect(render(createElement(PhoneField, { value: "07700 900123", onChange: noop }))).not.toContain("new-client-note");
    expect(render(createElement(PhoneField, { value: "07700 900123", onChange: noop }))).not.toContain("rung for an update");
    const bad = render(createElement(PhoneField, { value: "call me", onChange: noop }));
    expect(bad).toContain("does not look like a UK number");
    expect(bad).toContain('aria-invalid="true"');
  });
});

describe("preview, then create", () => {
  const base = { ready: true, busy: false, onBack: noop, onPreview: noop, onCreate: noop };
  it("shows Preview only until a preview is showing", () => {
    const html = render(createElement(PreviewCreateActions, { ...base, hasPreview: false }));
    expect(html).toContain("Preview");
    expect(html).not.toContain("Create");
  });
  it("swaps Preview for Create once the unchanged form has been previewed: Preview does not stay beside it", () => {
    const html = render(createElement(PreviewCreateActions, { ...base, hasPreview: true }));
    expect(html).toContain("Create");
    expect(html).not.toContain("Preview");
  });
  it("has no preview step at all for the by-hand form: Back and Create, whose checks are the same", () => {
    const html = render(createElement(PreviewCreateActions, { ...base, hasPreview: false, withPreview: false }));
    expect(html).toContain("Create");
    expect(html).toContain("Back");
    expect(html).not.toContain("Preview");
  });
  it("puts Back on the left and the one filled button on the right", () => {
    const html = render(createElement(PreviewCreateActions, { ...base, hasPreview: false }));
    expect(html).toContain("new-client-actions--split");
    expect(html.indexOf("Back")).toBeLessThan(html.indexOf("cf-btn--primary"));
    expect(html.match(/cf-btn--primary/g)?.length).toBe(1);
  });
  it("offers Back, not Cancel, while the first choice keeps its Cancel", () => {
    const html = render(createElement(PreviewCreateActions, { ...base, hasPreview: false }));
    expect(html).toContain("Back");
    expect(html).not.toContain("Cancel");
    expect(render(createElement(NewClientChoice, { onEmail: noop, onManual: noop, onMissing: noop, onCancel: noop }))).toContain("Cancel");
  });
  it("disables the filled button while the form is not ready, whichever it is", () => {
    for (const props of [{ hasPreview: true }, { hasPreview: false }, { hasPreview: false, withPreview: false }]) {
      const html = render(createElement(PreviewCreateActions, { ...base, ready: false, ...props }));
      expect(html.match(/disabled=""/g)?.length).toBe(1);
    }
  });
});

describe("the manual form", () => {
  const values = { first: "", last: "", email: "", phone: "", category: "", ...BLANK_MANUAL_EXTRAS };
  const html = render(
    createElement(ManualFields, {
      values,
      categories: [{ key: "crime", label: "Crime" }],
      onChange: noop,
      addressCheck: false,
      addressChecked: false,
      onAddressChecked: noop,
    }),
  );
  it("is wide, not long: the client's details in one column, the matter (needed) first in the other, then the address and brief details", () => {
    expect(html).toContain('class="new-client-columns"');
    const [left, right] = html.split('class="new-client-col"').slice(1);
    for (const label of ["First name", "Middle name", "Last name", "Date of birth", "NI number", "Email", "Phone"]) expect(left).toContain(label);
    expect(left).not.toContain("Address line 1");
    expect(right.indexOf("Matter")).toBeLessThan(right.indexOf("Address line 1"));
    expect(right.indexOf("Address line 1")).toBeLessThan(right.indexOf("Add a note"));
  });
  it("stars the names and the matter, never asks for a name to type, and leaves email unstarred", () => {
    expect(html).toContain("First name *");
    expect(html).toContain("Last name *");
    expect(html).toContain("Matter *");
    expect(html).not.toContain("Your name");
    expect(html).toContain("<label>Email<");
    expect(html).not.toContain("optional");
    expect(html.match(/required=""/g)?.length).toBe(3);
  });
  it("asks for the details the New Client Form collects, with no placeholder examples in the boxes", () => {
    for (const label of [
      "Middle name", "Date of birth", "NI number", "Address line 1",
      "Address line 2", "Address line 3", "Address line 4", "Postcode", "Add a note",
    ]) {
      expect(html).toContain(label);
    }
    expect(html).not.toContain("Title");
    expect(html).not.toContain("placeholder");
  });
  it("shows the telephone field with no reveal step and no test-client tick", () => {
    expect(html).toContain('type="tel"');
    expect(html).not.toContain("Add phone number");
    expect(html).not.toContain("test client");
    expect(html).not.toContain("checked");
  });
  it("shows the address-check box only when the hub asks for it", () => {
    expect(html).not.toContain("I have checked this email address");
    const asked = render(
      createElement(ManualFields, { values, categories: [], onChange: noop, addressCheck: true, addressChecked: false, onAddressChecked: noop }),
    );
    expect(asked).toContain("I have checked this email address");
  });
});

describe("the by-hand form's note and the dialog's corner", () => {
  it("calls the free-text box Add a note, not Brief details of the matter", () => {
    const html = render(createElement(ManualFields, { values: { first: "", last: "", email: "", phone: "", category: "", middle: "", dob: "", nino: "", address1: "", address2: "", address3: "", address4: "", postcode: "", matterDetails: "" }, categories: [], onChange: noop, addressCheck: false, addressChecked: false, onAddressChecked: noop }));
    expect(html).toContain("Add a note");
    expect(html).not.toContain("Brief details of the matter");
    expect(html).toContain('maxLength="80"');
  });
  it("the New client dialog no longer draws the cross; Escape and Back to Cancel still close it", () => {
    const source = readFileSync(fileURLToPath(new URL("./NewClientButton.tsx", import.meta.url)), "utf8");
    expect(source).not.toContain("DialogClose");
    expect(source).toContain('event.key === "Escape"');
  });
});
