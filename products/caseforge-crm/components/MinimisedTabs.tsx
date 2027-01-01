"use client";

import { demoWindows } from "@/lib/demoWindows";
import { countBadge, useHearingsUpcomingCount } from "@/lib/hearingsHost";
import { minimisedTabs, useMinimisedTabs } from "@/lib/minimisedTabs";
import { useIsPinned, windowPins } from "@/lib/windowPins";
import { useDemoWindows } from "./DemoWindows";
import { IconPin } from "./icons";

type Item = { key: string; id: string; title: string; seq: number; restore: () => void };

export function MinimisedTabs() {
  const windows = useDemoWindows();
  const others = useMinimisedTabs();
  const isPinned = useIsPinned();
  const upcoming = useHearingsUpcomingCount();

  const items: Item[] = [
    ...windows.filter((w) => w.open && w.minimised).map((w) => ({ key: `demo:${w.id}`, id: w.id, title: w.title, seq: w.minimisedSeq, restore: () => demoWindows.restore(w.id) })),
    ...others.map((t) => ({ key: `tab:${t.id}`, id: t.id, title: t.title, seq: t.seq, restore: () => minimisedTabs.remove(t.id) })),
  ].sort((a, b) => a.seq - b.seq);
  if (!items.length) return null;

  return (
    <div className="fw-tabs" role="group" aria-label="Minimised windows">
      {items.map((item) => {
        const count = item.id === "hearings-rail" && countBadge(upcoming);
        return (
          <button
            key={item.key}
            type="button"
            className="fw-tab"
            title={`Open ${item.title}`}
            aria-label={count ? `Open ${item.title}, ${upcoming} upcoming hearings` : `Open ${item.title}`}
            onClick={() => {
              item.restore();
              windowPins.bringForward(item.id);
            }}
          >
            {isPinned(item.id) && <IconPin filled className="fw-tab-pin" aria-hidden="true" />}
            <span className="fw-tab-title">{item.title}</span>
            {count && (
              <span className="window-count" aria-hidden="true">
                {upcoming}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}
