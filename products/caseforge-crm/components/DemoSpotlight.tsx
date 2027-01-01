"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { demoBridge } from "@/lib/demoBridge";
import { SPOT_START, spotClicked, spotFor } from "@/lib/demoSpotlight";
import type { Spot, SpotStep } from "@/lib/demoSpotlight";
import { demoWindows } from "@/lib/demoWindows";
import { IS_DEMO } from "./HeaderClock";

const KEY = "caseforge-client-viewer:demo-spotlight-done";
const TARGETS: Record<Exclude<SpotStep, "done">, { find: string; words: string }> = {
  demo: { find: ".header-demo", words: "Start here: press DEMO to open the practice windows." },
  client: { find: "#addAutoClientBtn, #addManualClientBtn", words: "Add a made-up client. Auto runs the case by itself; Manual waits for you at each step." },
};
const PAD = 6;
type Box = { x: number; y: number; w: number; h: number };

function doneBefore(): boolean {
  try {
    return window.sessionStorage.getItem(KEY) === "1";
  } catch {
    return false;
  }
}

const covered = () => Array.from(document.querySelectorAll(".help-tour-dim, [role='dialog']")).some((el) => el.checkVisibility({ opacityProperty: true, visibilityProperty: true }));

function boxOf(step: SpotStep): Box | null {
  if (step === "done") return null;
  const rects = Array.from(document.querySelectorAll(TARGETS[step].find))
    .filter((el) => !el.closest(".fw-away"))
    .map((el) => el.getBoundingClientRect())
    .filter((r) => r.width > 0);
  if (!rects.length) return null;
  const x = Math.min(...rects.map((r) => r.left)) - PAD;
  const y = Math.min(...rects.map((r) => r.top)) - PAD;
  return { x, y, w: Math.max(...rects.map((r) => r.right)) + PAD - x, h: Math.max(...rects.map((r) => r.bottom)) + PAD - y };
}

function Spotlight() {
  const [spot, setSpot] = useState<Spot>(SPOT_START);
  const [box, setBox] = useState<Box | null>(null);
  const now = useRef(spot);

  useEffect(() => {
    const change = (next: Spot) => {
      if (next === now.current) return;
      now.current = next;
      setSpot(next);
      if (next.step === "done") {
        try {
          window.sessionStorage.setItem(KEY, "1");
        } catch {

        }
      }
    };
    if (doneBefore()) return;
    const look = () => {
      change(spotFor(now.current, { windowsOpen: demoWindows.get().some((w) => w.open), clients: demoBridge()?.cards().length ?? 0 }));
      const at = now.current.lit && !covered() ? boxOf(now.current.step) : null;
      setBox((old) => (old && at && old.x === at.x && old.y === at.y && old.w === at.w && old.h === at.h ? old : at));
    };
    look();
    const timer = window.setInterval(look, 150);
    const click = (event: MouseEvent) => {
      const el = event.target as Element;
      const { step } = now.current;
      if (step === "done") return;
      change(spotClicked(now.current, el.closest(TARGETS[step].find) ? "target" : el.closest("button, a, [role='button']") ? "button" : "elsewhere"));
      look();
    };
    const key = (event: KeyboardEvent) => {
      if (event.key === "Escape" && now.current.lit) change({ ...now.current, lit: false });
    };
    document.addEventListener("click", click, true);
    document.addEventListener("keydown", key);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("click", click, true);
      document.removeEventListener("keydown", key);
    };
  }, []);

  if (!box || !spot.lit || spot.step === "done") return null;
  const under = box.y + box.h + 12;
  const above = under + 80 > window.innerHeight;
  return createPortal(
    <>
      <div className="demo-spot" aria-hidden="true" style={{ left: box.x, top: box.y, width: box.w, height: box.h }} />
      <p className="demo-spot-words" role="status" style={{ left: Math.max(16, box.x), ...(above ? { bottom: window.innerHeight - box.y + 12 } : { top: under }) }}>
        {TARGETS[spot.step].words}
      </p>
    </>,
    document.body,
  );
}

export function DemoSpotlight() {
  return IS_DEMO ? <Spotlight /> : null;
}
