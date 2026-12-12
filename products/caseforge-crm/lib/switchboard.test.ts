import { describe, expect, it } from "vitest";
import { SCRIPT, greeting, nextStep, reachableOutcomes, sayFor, withVat } from "./switchboard";

describe("greeting", () => {
  it("is morning before noon and afternoon after, by London time", () => {
    expect(greeting(new Date("2026-11-30T09:00:00Z"))).toBe("Good morning");
    expect(greeting(new Date("2026-11-30T14:00:00Z"))).toBe("Good afternoon");
  });
  it("opens the script with the greeting, the firm and the name question", () => {
    const text = sayFor(SCRIPT.steps[SCRIPT.start], new Date("2026-11-30T09:00:00Z"));
    expect(text.startsWith(`Good morning, ${SCRIPT.firmName}.`)).toBe(true);
    expect(text).toMatch(/name/);
  });
});

describe("script", () => {
  it("every step leads somewhere that exists", () => {
    for (const s of Object.values(SCRIPT.steps)) {
      for (const id of [s.next, ...(s.options ?? []).map((o) => o.next)]) if (id) expect(SCRIPT.steps[id]).toBeDefined();
    }
  });
  it("ends in no capacity for legal aid housing", () => {
    const topic = SCRIPT.steps.topic;
    const housing = SCRIPT.steps[nextStep(topic, 1)!];
    const end = SCRIPT.steps[nextStep(housing, 0)!];
    expect(end.outcome).toBe("no capacity");
    expect(end.say).toMatch(/legal aid housing/);
  });
  it("a non-family enquiry is treated as a new prospect and ends", () => {
    expect(SCRIPT.steps[nextStep(SCRIPT.steps.topic, 3)!].end).toBe(true);
  });
  it("reaches the outcomes the script uses", () => {
    expect([...reachableOutcomes()].sort()).toEqual(["message", "no capacity", "referred"]);
  });
});

describe("prices", () => {
  it("prices stamp and sign per person, per page", () => {
    expect(SCRIPT.stampAndSign.about).toMatch(/per person, per page/);
    expect(SCRIPT.stampAndSign.pages.map((p) => p.price)).toEqual(["£20", "£10", "£5"]);
  });
  it("has the oaths answers", () => {
    expect(SCRIPT.services.find((s) => s.label === "Commissioner of oaths")?.answer).toBe("Yes");
  });
  it("puts the total with VAT in brackets, and leaves other prices alone", () => {
    expect(withVat("£250 + VAT")).toBe("£250 + VAT (£300)");
    expect(withVat("£1,200 + VAT")).toBe("£1,200 + VAT (£1,440)");
    expect(withVat("£240")).toBe("£240");
    expect(withVat("Hourly rate")).toBe("Hourly rate");
  });
  it("asks what the employer will pay on an employment settlement", () => {
    const prices = SCRIPT.steps[nextStep(SCRIPT.steps.topic, 2)!];
    expect(SCRIPT.steps[nextStep(prices, 2)!].say).toMatch(/employer willing to pay/);
  });
  it("a price enquiry is reachable from the topic step and ends", () => {
    const prices = SCRIPT.steps[nextStep(SCRIPT.steps.topic, 2)!];
    expect(prices.showPrices).toBe(true);
    expect(SCRIPT.steps[nextStep(prices, 0)!].end).toBe(true);
  });
});

describe("chartTree", () => {
  it("draws every step but the close, and every leaf is an outcome", async () => {
    const { chartTree } = await import("./switchboard");
    const leaves: string[] = [];
    const walk = (n: ReturnType<typeof chartTree>) => (n.children.length ? n.children.forEach(walk) : leaves.push(n.step.outcome ?? "NONE"));
    walk(chartTree());
    expect(leaves.length).toBeGreaterThan(5);
    expect(leaves).not.toContain("NONE");
  });
});

describe("layoutChart", () => {
  it("never overlaps two boxes on the same level and keeps every box inside the chart", async () => {
    const { chartTree, layoutChart, CHART } = await import("./switchboard");
    const { placed, width, height } = layoutChart(chartTree());
    for (const a of placed) {
      expect(a.x - CHART.nodeW / 2).toBeGreaterThanOrEqual(0);
      expect(a.x + CHART.nodeW / 2).toBeLessThanOrEqual(width);
      expect(a.y + CHART.nodeH / 2).toBeLessThanOrEqual(height);
      for (const b of placed) if (a !== b && a.depth === b.depth) expect(Math.abs(a.x - b.x)).toBeGreaterThanOrEqual(CHART.nodeW);
    }
  });
});
