
import { useSyncExternalStore } from "react";

export type MinimisedTab = { id: string; title: string; seq: number };

let seqCounter = 0;

export function nextMinimisedSeq(): number {
  return ++seqCounter;
}

export function addTab(tabs: MinimisedTab[], id: string, title: string, seq: number = nextMinimisedSeq()): MinimisedTab[] {
  if (tabs.some((t) => t.id === id)) return tabs.map((t) => (t.id === id ? { ...t, title } : t));
  return [...tabs, { id, title, seq }];
}

export function removeTab(tabs: MinimisedTab[], id: string): MinimisedTab[] {
  return tabs.some((t) => t.id === id) ? tabs.filter((t) => t.id !== id) : tabs;
}

const ROW_START = { x: 80, y: 24 };

export function flightVector(centre: { x: number; y: number }, vpHeight: number): { x: number; y: number } {
  return { x: Math.round(ROW_START.x - centre.x), y: Math.round(vpHeight - ROW_START.y - centre.y) };
}

let state: MinimisedTab[] = [];
const listeners = new Set<() => void>();
const serverSnapshot: MinimisedTab[] = [];

function set(next: MinimisedTab[]) {
  if (next === state) return;
  state = next;
  listeners.forEach((l) => l());
}

export const minimisedTabs = {
  subscribe(listener: () => void) {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  get: () => state,
  add: (id: string, title: string) => set(addTab(state, id, title)),
  remove: (id: string) => set(removeTab(state, id)),
  has: (id: string) => state.some((t) => t.id === id),
};

export function useMinimisedTabs(): MinimisedTab[] {
  return useSyncExternalStore(minimisedTabs.subscribe, minimisedTabs.get, () => serverSnapshot);
}

export function useIsMinimised(id: string): boolean {
  return useSyncExternalStore(
    minimisedTabs.subscribe,
    () => minimisedTabs.has(id),
    () => false,
  );
}
