"use client";

import { useCallback, useEffect, useState } from "react";
import { StatusBoardTable } from "./StatusBoardCompact";
import { registerRefresher } from "@/lib/refreshAll";
import { FAILURE_LINE, findTeaser } from "@/lib/frontPageTeasers";
import type { TeaserSummary } from "@/lib/frontPageTeasers";

type Loaded = { state: "loading" } | { state: "failed" } | { state: "ready"; summary: TeaserSummary; at: Date };

export function StatusBoardBody({ reloadRef }: { reloadRef?: { current: (() => Promise<void> | void) | null } }) {
  const [loaded, setLoaded] = useState<Loaded>({ state: "loading" });
  const load = useCallback((): Promise<void> => {
    const teaser = findTeaser("status-board");
    if (!teaser) return Promise.resolve();
    return teaser
      .load()
      .then((summary) => setLoaded({ state: "ready", summary, at: new Date() }))
      .catch(() => setLoaded((l) => (l.state === "ready" ? l : { state: "failed" })));
  }, []);

  useEffect(() => registerRefresher(load), [load]);
  useEffect(() => {
    void load();
    if (reloadRef) reloadRef.current = load;
    return () => {
      if (reloadRef) reloadRef.current = null;
    };
  }, [load, reloadRef]);

  return (
    <>
      {loaded.state === "loading" && <p className="teaser-muted">Loading…</p>}
      {loaded.state === "failed" && (
        <p className="teaser-muted" role="alert">
          {FAILURE_LINE}
        </p>
      )}
      {loaded.state === "ready" &&
        (loaded.summary.rows && loaded.summary.rows.length > 0 ? <StatusBoardTable items={loaded.summary.rows} onChanged={() => void load()} /> : <p className="teaser-muted">No open matters yet.</p>)}
    </>
  );
}
