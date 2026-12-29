
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ConflictCheck } from "@/lib/conflictCheck";
import type { CaseReviewAnswer } from "@/lib/caseReviewTypes";
import { stubConflictCheck } from "@/lib/stubConflict";
import { DEMO_PRINCIPAL } from "@/lib/stubFirm";

const state: { check: ConflictCheck | null; error: string } = { check: null, error: "" };

vi.mock("@/lib/conflictCheck", async (importActual) => {
  const actual = await importActual<typeof import("@/lib/conflictCheck")>();
  return {
    ...actual,
    useConflictCheck: () => ({ check: state.check, error: state.error, setCheck: () => {}, setError: () => {} }),
  };
});

const { ConflictCheckPanel } = await import("./ConflictCheckPanel");

const NONE: Record<string, CaseReviewAnswer> = {};
const CLEARED = { r_check_conflict: { text: "2026-09-18" } } as unknown as Record<string, CaseReviewAnswer>;

function render(opts: { answers?: Record<string, CaseReviewAnswer> } = {}): string {
  return renderToStaticMarkup(
    createElement(ConflictCheckPanel, { matterId: "9002", answers: opts.answers ?? NONE }),
  );
}

function text(html: string): string {
  return html.replace(/<[^>]+>/g, " ").replace(/&#x27;/g, "'").replace(/\s+/g, " ");
}

beforeEach(() => {
  state.check = null;
  state.error = "";
});

describe("ConflictCheckPanel", () => {
  it("while loading, draws nothing at all", () => {
    expect(render()).toBe("");
  });

  it("never checked (9001): draws nothing, however the forms are answered, and never asks for a check to be run", () => {
    state.check = stubConflictCheck("9001");
    expect(render()).toBe("");
    expect(render({ answers: CLEARED })).toBe("");
  });

  it("has no button in any state, and no wording that asks for the check to be run", () => {
    for (const id of ["9002", "9003"]) {
      state.check = stubConflictCheck(id);
      const html = render({ answers: CLEARED });
      expect(html).not.toContain("<button");
      expect(html).not.toMatch(/Run (it again|the conflict check|the check)|Run it again/);
      expect(html).not.toContain("cf2-run");
    }
    state.check = { ...stubConflictCheck("9002"), stale: true };
    expect(render()).not.toMatch(/Run it again/);
    state.check = null;
    state.error = "Could not load the conflict check.";
    expect(render()).not.toContain("<button");
  });

  it("no matches (9003): says none found, lists the gap and who recorded the check", () => {
    state.check = stubConflictCheck("9003");
    const html = render();
    const t = text(html);
    expect(html).toContain("No matches found.");
    expect(html).toContain('data-level="warn"');
    expect(t).toContain("matched on name alone");
    expect(html).not.toContain("aud-conflict-matches");
    expect(t).toContain(`Recorded by ${DEMO_PRINCIPAL} on 10 September 2026. Compared with 3 other clients and 2 other parties on file.`);
  });

  it("possible matches (9002): alert headline, one line per match with strength, matter and reasons", () => {
    state.check = stubConflictCheck("9002");
    const html = render();
    const t = text(html);
    expect(html).toContain('role="alert"');
    expect(html).toContain("1 possible match to read before the conflict row is answered.");
    expect(html.match(/<li class="aud-conflict-match"/g)).toHaveLength(2);
    expect(html).toContain('data-strength="strong"');
    expect(html).toContain('data-strength="weak"');
    expect(t).toContain("Strong Respondent on this matter: Sam Stubrespondent may be Samuel Stubrespondent, client in another matter (260601/03FL, closed).");
    expect(t).toContain("Matched on: similar name, same date of birth.");
    expect(t).toContain("This client may be Second Stubperson, respondent in another matter (261001/01FL). Our client there: Stub Testperson.");

    expect(html).not.toMatch(/@|\+44|\b0\d{9,10}\b|\d{2}\/\d{2}\/\d{4}|\d{4}-\d{2}-\d{2}(?!T)/);
  });

  it("possible matches while the forms say cleared: adds the disagreement line", () => {
    state.check = stubConflictCheck("9002");
    expect(render({ answers: CLEARED })).toContain("The forms say the conflict check is cleared while possible matches are listed.");
  });

  it("a stale check with held-back matches: says the people changed and counts what is not listed", () => {
    state.check = { ...stubConflictCheck("9002"), stale: true, held_back: 1 };
    const html = render();
    expect(html).toContain("The people recorded on this matter have changed since this check was run.");

    expect(html).toContain("1 weaker match is not listed.");
    expect(html).not.toContain("1 weaker matches");
  });

  it("an error: shows it as an alert, with no button", () => {
    state.error = "Could not load the conflict check.";
    const html = render();
    expect(html).toContain('<p class="cf2-error" role="alert">Could not load the conflict check.</p>');
    expect(html).not.toContain("aud-conflict-notice");
    expect(html).not.toContain("<button");
  });
});
