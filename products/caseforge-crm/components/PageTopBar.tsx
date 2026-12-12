"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { BackToHome } from "./BackToHome";
import { ScreenshotButton } from "./ScreenshotButton";

const SLOT_ID = "page-topbar-slot";

export function PageTopBar() {
  return (
    <div className="page-topbar">
      <BackToHome />
      <ScreenshotButton where="page" />
      <span id={SLOT_ID} className="page-topbar-slot" />
    </div>
  );
}

const clock = (at: Date) => at.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/London" });

export function TopBarRefresh({ onRefresh, busy = false, at }: { onRefresh: () => void; busy?: boolean; at?: Date | null }) {
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  const [finished, setFinished] = useState<Date | null>(null);
  const wasBusy = useRef(false);
  useEffect(() => setSlot(document.getElementById(SLOT_ID)), []);
  useEffect(() => {
    if (wasBusy.current && !busy) setFinished(new Date());
    wasBusy.current = busy;
  }, [busy]);
  const shown = at ?? finished;
  const body = (
    <>
      {shown && <span className="page-topbar-at">Last refreshed {clock(shown)}</span>}
      <button type="button" className="cf-btn cf-btn--neutral" disabled={busy} onClick={onRefresh}>
        {busy ? "Refreshing…" : "Refresh"}
      </button>
    </>
  );
  return slot ? createPortal(body, slot) : null;
}
