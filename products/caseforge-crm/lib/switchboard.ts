
import { FIRM_FULL_NAME } from "./firmDefaults";
import raw from "./switchboardScript.json";

export type Outcome = "taken on" | "no capacity" | "referred" | "message";
export interface ScriptOption { label: string; next: string }
export interface ScriptStep {
  title: string;
  short: string;
  say: string;
  hint?: string;
  greet?: boolean;
  showPrices?: boolean;
  end?: boolean;
  close?: boolean;
  outcome?: Outcome;
  next?: string;
  options?: ScriptOption[];
}
export interface PriceLine { group: string; label: string; price: string; note?: string }
export interface ServiceLine { label: string; answer: string; note?: string }
export interface StampAndSign { group: string; about: string; pages: { label: string; price: string }[] }
export interface Script { stampAndSign: StampAndSign; firmName: string; start: string; steps: Record<string, ScriptStep>; prices: PriceLine[]; services: ServiceLine[] }

export const SCRIPT = { ...raw, firmName: FIRM_FULL_NAME } as unknown as Script;

export function greeting(now: Date = new Date()): string {
  const hour = Number(new Intl.DateTimeFormat("en-GB", { hour: "numeric", hourCycle: "h23", timeZone: "Europe/London" }).format(now));
  return hour < 12 ? "Good morning" : "Good afternoon";
}

export function sayFor(step: ScriptStep, now: Date = new Date(), script: Script = SCRIPT): string {
  const body = step.say.replaceAll("{firmName}", script.firmName);
  return step.greet ? `${greeting(now)}, ${script.firmName}. ${body}` : body;
}

export function withVat(price: string): string {
  const m = /^£([\d,]+) \+ VAT$/.exec(price);
  if (!m) return price;
  const gross = (Number(m[1].replaceAll(",", "")) * 120) / 100;
  return `${price} (£${gross.toLocaleString("en-GB")})`;
}

export function nextStep(step: ScriptStep, choice?: number): string | null {
  if (step.options) return choice !== undefined ? (step.options[choice]?.next ?? null) : null;
  return step.next ?? null;
}

export function reachableOutcomes(script: Script = SCRIPT, from: string = script.start, seen = new Set<string>()): Set<Outcome> {
  const out = new Set<Outcome>();
  if (seen.has(from)) return out;
  seen.add(from);
  const step = script.steps[from];
  if (!step) return out;
  if (step.outcome) out.add(step.outcome);
  for (const id of [step.next, ...(step.options ?? []).map((o) => o.next)]) {
    if (id) for (const o of reachableOutcomes(script, id, seen)) out.add(o);
  }
  return out;
}

export interface ChartNode { id: string; edge?: string; step: ScriptStep; children: ChartNode[] }

export function chartTree(script: Script = SCRIPT, id: string = script.start, edge?: string, path: string[] = []): ChartNode {
  const step = script.steps[id];
  const kids: { to: string; edge?: string }[] = step.options ? step.options.map((o) => ({ to: o.next, edge: o.label })) : step.next ? [{ to: step.next }] : [];
  const children = path.includes(id) ? [] : kids.filter((k) => !script.steps[k.to]?.close).map((k) => chartTree(script, k.to, k.edge, [...path, id]));
  return { id, edge, step, children };
}

export const CHART = { unit: 170, level: 130, nodeW: 150, nodeH: 64, pad: 24 } as const;
export interface Placed { node: ChartNode; x: number; y: number; depth: number; parent?: Placed }

export function layoutChart(root: ChartNode): { placed: Placed[]; width: number; height: number } {
  const placed: Placed[] = [];
  let leaf = 0;
  let deepest = 0;
  const place = (node: ChartNode, depth: number, parent?: Placed): Placed => {
    const me: Placed = { node, x: 0, y: CHART.pad + CHART.nodeH / 2 + depth * CHART.level, depth, parent };
    placed.push(me);
    deepest = Math.max(deepest, depth);
    if (node.children.length === 0) {
      me.x = CHART.pad + CHART.unit / 2 + leaf++ * CHART.unit;
    } else {
      const kids = node.children.map((c) => place(c, depth + 1, me));
      me.x = (kids[0].x + kids[kids.length - 1].x) / 2;
    }
    return me;
  };
  place(root, 0);
  return { placed, width: CHART.pad * 2 + Math.max(leaf, 1) * CHART.unit, height: CHART.pad * 2 + CHART.nodeH + deepest * CHART.level };
}

export function wrapLabel(text: string, max = 20): string[] {
  const lines: string[] = [];
  for (const word of text.split(/\s+/).filter(Boolean)) {
    const last = lines[lines.length - 1];
    if (last !== undefined && (last + " " + word).length <= max) lines[lines.length - 1] = last + " " + word;
    else lines.push(word);
  }
  return lines;
}
