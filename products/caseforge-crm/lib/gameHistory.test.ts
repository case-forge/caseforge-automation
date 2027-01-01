
import { describe, expect, it } from "vitest";

type Card = { id: string; column: string; waiting: boolean; step: string | null };
type Email = { referral: { id: string }; workspace: unknown };
type Engine = { fns: { caseflowBoard(): { cards: Card[] } }; state: { emails: Email[] } };
type Action = Record<string, unknown> & { type: string };
type Moved = { moved: number; events: { label: string }[] };

const at = (path: string) => new URL(`../../training-engine/engine/${path}`, import.meta.url).href;

async function game() {
  const { createEngine } = await import(  at("engine.js"));
  const { handlerFor } = await import(  at("dispatch.js"));
  const { controls } = await import(  at("history.js"));
  const api: Engine = createEngine({});
  const act = (action: Action) => handlerFor(action.type)(api, action);
  act({ type: "new-matter" });
  const id = api.state.emails[0].referral.id;
  const card = (of = id) => api.fns.caseflowBoard().cards.find((c) => c.id === of)!;
  const state = (of = id) => JSON.stringify(api.state.emails.find((e) => e.referral.id === of));
  const step = () => (card().waiting ? act({ type: "draft-send" }) : act({ type: "caseflow-next" }));
  return { api, act, id, card, state, step, controls: (of = id) => controls(api)[of] as { back: number; again: number; percent: number; finished: boolean } };
}

describe("a demo client's back and forward", () => {
  it("goes back to exactly what the case was, and forward again to exactly what it became, random replies included", async () => {
    const g = await game();
    const seen = [g.state()];
    for (let i = 0; i < 25; i++) {
      g.step();
      if (g.controls().back === seen.length) seen.push(g.state());
    }
    expect(seen.length).toBeGreaterThan(12);
    for (let i = seen.length - 2; i >= 0; i--) {
      expect((g.act({ type: "step-back", id: g.id }) as Moved).moved).toBe(-1);
      expect(g.state()).toBe(seen[i]);
    }
    expect((g.act({ type: "step-back", id: g.id }) as Moved).moved).toBe(0);
    for (let i = 1; i < seen.length; i++) {
      g.act({ type: "step-again", id: g.id });
      expect(g.state()).toBe(seen[i]);
    }
    expect(g.controls().again).toBe(0);
  });

  it("goes a whole stage at a time, to the end of the case and back to its start", async () => {
    const g = await game();
    const stages = [g.card().column];
    for (let i = 0; i < 60 && !g.controls().finished; i++) {
      const was = g.card().column;
      const moved = g.act({ type: "stage-forward", id: g.id }) as Moved;
      expect(moved.moved).toBeGreaterThan(0);
      expect(g.card().column).not.toBe(was);
      stages.push(g.card().column);
    }
    expect(g.controls()).toMatchObject({ finished: true, percent: 100 });
    for (let i = stages.length - 2; i >= 0; i--) {
      g.act({ type: "stage-back", id: g.id });
      expect(g.card().column).toBe(stages[i]);
    }
    expect(g.controls().back).toBe(0);
  });

  it("moves only the client whose control was pressed", async () => {
    const g = await game();
    g.step();
    g.step();
    const first = g.state();
    g.act({ type: "new-matter" });
    const second = g.api.state.emails.find((e) => e.referral.id !== g.id)!.referral.id;
    g.act({ type: "stage-forward", id: second });
    g.act({ type: "step-back", id: second });
    expect(g.state()).toBe(first);
  });

  it("a new step after going back drops the old way forward, and a client that is gone is ignored", async () => {
    const g = await game();
    for (let i = 0; i < 4; i++) g.step();
    g.act({ type: "step-back", id: g.id });
    expect(g.controls().again).toBe(1);
    g.step();
    expect(g.controls().again).toBe(0);
    expect((g.act({ type: "stage-forward", id: "nobody" }) as Moved).moved).toBe(0);
  });

  it("counts part of a stage for the steps done towards it, and never goes down on the way", async () => {
    const g = await game();
    let last = g.controls().percent;
    let between = 0;
    for (let i = 0; i < 200 && !g.controls().finished; i++) {
      g.step();
      const now = g.controls().percent;
      expect(now).toBeGreaterThanOrEqual(last);
      if (now % 11 !== 0) between += 1;
      last = now;
    }
    expect(last).toBe(100);
    expect(between).toBeGreaterThan(3);
  });
});

describe("the clients in the Inbox", () => {
  it("each has an animal of its own, kept when it is moved, and a freed one is used again", async () => {
    const g = await game();
    const tokens = () => (g.api.fns.caseflowBoard().cards as unknown as { id: string; token: number }[]).map((c) => [c.id, c.token] as const);
    for (let i = 0; i < 5; i++) g.act({ type: "new-matter" });
    const before = new Map(tokens());
    expect(new Set(before.values()).size).toBe(6);
    const [top, second] = tokens().map(([id]) => id);
    g.act({ type: "move-email", id: top, to: 5 });
    expect(tokens()[5][0]).toBe(top);
    expect(tokens()[0][0]).toBe(second);
    for (const [id, token] of tokens()) expect(before.get(id)).toBe(token);
    g.act({ type: "move-email", id: "nobody", to: 0 });
    expect(tokens()).toHaveLength(6);
    const freed = before.get(second)!;
    g.act({ type: "delete-email", id: second });
    g.act({ type: "new-matter" });
    expect(tokens()[0][1]).toBe(freed);
  });

  it("the board ends at Concluded", async () => {
    const g = await game();
    const { columns } = g.api.fns.caseflowBoard() as unknown as { columns: { key: string }[] };
    expect(columns.at(-1)!.key).toBe("concluded");
  });
});
