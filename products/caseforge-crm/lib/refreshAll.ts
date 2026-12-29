import { useSyncExternalStore } from "react";
import { refreshAutoSend } from "./autoSendStore";
import { refreshStatusBoardRows } from "./statusBoardRows";

type Refresher = () => Promise<unknown> | void;

const refreshers = new Set<Refresher>();
const listeners = new Set<() => void>();
let snapshot: { busy: boolean; at: Date | null } = { busy: false, at: null };

function emit(next: { busy: boolean; at: Date | null }): void {
  snapshot = next;
  for (const l of listeners) l();
}

export function registerRefresher(fn: Refresher): () => void {
  refreshers.add(fn);
  return () => {
    refreshers.delete(fn);
  };
}

export async function refreshAll(): Promise<void> {
  if (snapshot.busy) return;
  emit({ busy: true, at: snapshot.at });
  const panels = [...refreshers].map((fn) => Promise.resolve().then(fn));
  await Promise.allSettled([refreshAutoSend(), refreshStatusBoardRows(), ...panels]);
  emit({ busy: false, at: new Date() });
}

const subscribe = (l: () => void) => {
  listeners.add(l);

  if (snapshot.at === null) emit({ busy: snapshot.busy, at: new Date() });
  return () => {
    listeners.delete(l);
  };
};

export function useRefreshAll(): { busy: boolean; at: Date | null } {
  return useSyncExternalStore(subscribe, () => snapshot, () => ({ busy: false, at: null }));
}

export const updatedTime = (at: Date): string => at.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
