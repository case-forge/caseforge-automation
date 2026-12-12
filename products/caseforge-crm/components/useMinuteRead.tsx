"use client";

import { REFRESH_MS } from "@/lib/healthTiers";
import { useCallback, useEffect, useRef, useState } from "react";

function clock(date: Date | null): string {
  return date ? date.toLocaleTimeString("en-GB", { timeZone: "Europe/London", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
}

type Read = (alive: () => boolean) => Promise<void>;

export function useMinuteRead(read: Read): { updatedAt: Date | null; busy: boolean; refresh: () => void } {
  const [busy, setBusy] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const alive = useRef(true);

  const once = useCallback(async () => {
    await read(() => alive.current);
    if (alive.current) setUpdatedAt(new Date());
  }, [read]);

  const refresh = useCallback(() => {
    setBusy(true);
    void once().finally(() => {
      if (alive.current) setBusy(false);
    });
  }, [once]);

  useEffect(() => {
    alive.current = true;
    void once();

    const tick = window.setInterval(() => {
      if (document.visibilityState === "visible") void once();
    }, REFRESH_MS);
    const onVisible = () => {
      if (document.visibilityState === "visible") void once();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      alive.current = false;
      window.clearInterval(tick);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [once]);

  return { updatedAt, busy, refresh };
}

export function RefreshHead({ updatedAt, busy, refresh }: ReturnType<typeof useMinuteRead>) {
  return (
    <div className="system-health-head">
      <p className="system-health-updated" role="status">
        {updatedAt ? `Updated ${clock(updatedAt)}. Refreshes every minute.` : ""}
      </p>
      <button type="button" className="cf-btn cf-btn--secondary system-health-refresh" disabled={busy} onClick={refresh}>
        {busy ? "Checking" : "Refresh now"}
      </button>
    </div>
  );
}
