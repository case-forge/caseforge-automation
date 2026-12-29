"use client";

import { useSyncExternalStore } from "react";
import { createPortal } from "react-dom";

const never = () => () => undefined;

export function BugReportSaid({ text }: { text: string }) {
  const inBrowser = useSyncExternalStore(never, () => true, () => false);
  if (!inBrowser) return null;
  return createPortal(
    <p className="bug-said" role="status" data-shown={text ? "" : undefined}>
      {text}
    </p>,
    document.body,
  );
}
