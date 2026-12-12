"use client";

import { useEffect } from "react";
import { faviconColour, faviconHref, isMarkedTab, markedColour, type FaviconColour as Colour } from "../lib/favicon";
import { faviconLock, subscribeFaviconLock } from "../lib/faviconLock";

function currentTheme(): "light" | "dark" {
  const set = document.documentElement.getAttribute("data-theme");
  if (set === "light" || set === "dark") return set;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

let markedTimer: number | undefined;

export function applyFavicon(): Colour {
  document.querySelectorAll('link[rel~="icon"]').forEach((el) => {
    if (el.id !== "app-favicon") el.remove();
  });
  let link = document.getElementById("app-favicon") as HTMLLinkElement | null;
  const colour = faviconLock() ?? faviconColour(currentTheme());
  if (!link) {
    link = document.createElement("link");
    link.id = "app-favicon";
    link.rel = "icon";
    document.head.appendChild(link);
  }
  const demo = process.env.NEXT_PUBLIC_CASEFORGE_DEMO === "1";
  const marked = isMarkedTab(window.location.hostname, demo);
  const markedHref = faviconHref(markedColour(currentTheme(), demo));
  const plainHref = faviconHref(colour);
  const first = !link.getAttribute("href");
  const href = marked && !first ? markedHref : plainHref;
  if (marked && first) {
    window.clearTimeout(markedTimer);
    markedTimer = window.setTimeout(applyFavicon, 200);
  }
  if (link.getAttribute("href") !== href) {
    link.setAttribute("type", "image/svg+xml");
    link.setAttribute("href", href);
  }
  return colour;
}

export function FaviconColour() {
  useEffect(() => {
    const apply = () => applyFavicon();
    apply();
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const observer = new MutationObserver(apply);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

    const headObserver = new MutationObserver(apply);
    headObserver.observe(document.head, { childList: true });
    media.addEventListener("change", apply);
    const unsubscribe = subscribeFaviconLock(apply);
    return () => {
      window.clearTimeout(markedTimer);
      unsubscribe();
      observer.disconnect();
      headObserver.disconnect();
      media.removeEventListener("change", apply);
    };
  }, []);
  return null;
}
