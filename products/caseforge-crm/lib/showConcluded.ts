"use client";

import { useCallback, useSyncExternalStore } from "react";
import { concludedStatus } from "./types";
import type { ClientMatch } from "./types";

export type ConcludedScope = "lists" | "search";

export const CONCLUDED_STORAGE_KEYS: Record<ConcludedScope, string> = {
  lists: "viewer.showConcluded.lists",
  search: "viewer.showConcluded.search",
};

export const CONCLUDED_DEFAULTS: Record<ConcludedScope, boolean> = { lists: false, search: true };

export function concludedScope(listSource: string | null | undefined): ConcludedScope | null {
  if (!listSource) return "search";
  if (listSource === "Concluded") return null;
  return "lists";
}

export function isConcluded(match: ClientMatch): boolean {
  return concludedStatus(match) !== null;
}

export function filterConcluded(results: ClientMatch[], show: boolean): ClientMatch[] {
  return show ? results : results.filter((match) => !isConcluded(match));
}

export function parseShow(raw: string | null, scope: ConcludedScope): boolean {
  if (raw === "1") return true;
  if (raw === "0") return false;
  return CONCLUDED_DEFAULTS[scope];
}

const listeners = new Set<() => void>();

const memory = new Map<string, string>();

function readRaw(key: string): string | null {
  const held = memory.get(key);
  if (held !== undefined) return held;
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeRaw(key: string, value: string) {
  memory.set(key, value);
  try {
    window.localStorage.setItem(key, value);
  } catch {

  }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useShowConcluded(scope: ConcludedScope | null): [boolean, (next: boolean) => void] {
  const key = scope ? CONCLUDED_STORAGE_KEYS[scope] : "";
  const show = useSyncExternalStore(
    subscribe,
    () => (scope ? parseShow(readRaw(key), scope) : true),
    () => (scope ? CONCLUDED_DEFAULTS[scope] : true),
  );
  const set = useCallback((next: boolean) => {
    if (key) writeRaw(key, next ? "1" : "0");
  }, [key]);
  return [show, set];
}
