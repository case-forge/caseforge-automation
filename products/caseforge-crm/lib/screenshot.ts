
import { useSyncExternalStore } from "react";

const KEEP_ERRORS = 20;
const errors: string[] = [];

export function noteError(message: string): void {
  errors.push(message.slice(0, 500));
  if (errors.length > KEEP_ERRORS) errors.shift();
}

export function pageErrors(): string[] {
  return [...errors];
}

export function watchPageErrors(): () => void {
  const onError = (event: ErrorEvent) => noteError(String(event.message));
  const onRejection = (event: PromiseRejectionEvent) => noteError(`Unhandled: ${String(event.reason)}`);
  window.addEventListener("error", onError);
  window.addEventListener("unhandledrejection", onRejection);
  return () => {
    window.removeEventListener("error", onError);
    window.removeEventListener("unhandledrejection", onRejection);
  };
}

export function captureDetails() {
  return {
    page: window.location.pathname + window.location.search,
    title: document.title,

    theme: document.documentElement.getAttribute("data-theme") ?? (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"),
    browser: navigator.userAgent.slice(0, 400),
    width: window.innerWidth,
    height: window.innerHeight,
  };
}

export async function capturePage(whole = false): Promise<string> {
  const { domToPng } = await import("modern-screenshot");
  const root = document.documentElement;
  return domToPng(root, {
    width: whole ? Math.max(root.scrollWidth, window.innerWidth) : window.innerWidth,
    height: whole ? Math.max(root.scrollHeight, window.innerHeight) : window.innerHeight,
    scale: whole ? 1 : Math.min(window.devicePixelRatio || 1, 2),
    backgroundColor: getComputedStyle(document.body).backgroundColor,
    features: { restoreScrollPosition: !whole },
  });
}

const COUNT_KEY = "crm-screenshots-saved-v1";
const countListeners = new Set<() => void>();

export function screenshotCount(): number {
  try {
    return Number.parseInt(window.sessionStorage.getItem(COUNT_KEY) ?? "0", 10) || 0;
  } catch {
    return 0;
  }
}

export function countScreenshot(): void {
  try {
    window.sessionStorage.setItem(COUNT_KEY, String(screenshotCount() + 1));
  } catch {

  }
  for (const listener of countListeners) listener();
}

export function useScreenshotCount(): number {
  return useSyncExternalStore(
    (listener) => {
      countListeners.add(listener);
      return () => countListeners.delete(listener);
    },
    screenshotCount,
    () => 0,
  );
}

export function keepMenusOpen(el: HTMLElement): () => void {
  const keep = (event: Event) => event.stopPropagation();
  const noFocus = (event: Event) => event.preventDefault();
  el.addEventListener("pointerdown", keep);
  el.addEventListener("mousedown", noFocus);
  return () => {
    el.removeEventListener("pointerdown", keep);
    el.removeEventListener("mousedown", noFocus);
  };
}
