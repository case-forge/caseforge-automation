
export type FaviconColour = "black" | "white";

export type MarkedColour = "blue" | "yellow" | "orange" | "violet";

export const FAVICON_VERSION = 6;

export function faviconColour(theme: "light" | "dark"): FaviconColour {
  return theme === "dark" ? "white" : "black";
}

export function isPreviewHost(hostname: string): boolean {
  const host = hostname.trim().toLowerCase();
  if (!host || host === "localhost") return false;
  if (host.endsWith(".ts.net")) return true;
  const ip = /^(\d{1,3})\.(\d{1,3})\.\d{1,3}\.\d{1,3}$/.exec(host);
  if (ip) return Number(ip[1]) === 100 && Number(ip[2]) >= 64 && Number(ip[2]) <= 127;
  return !host.includes(".") && !host.includes(":");
}

export function faviconHref(colour: FaviconColour | MarkedColour): string {
  return `/caseforge-favicon-${colour}.svg?v=${FAVICON_VERSION}`;
}

export function isMarkedTab(hostname: string, demo: boolean): boolean {
  return demo || isPreviewHost(hostname);
}

export function markedColour(theme: "light" | "dark", demo: boolean): MarkedColour {
  if (demo) return theme === "dark" ? "orange" : "violet";
  return theme === "dark" ? "yellow" : "blue";
}
