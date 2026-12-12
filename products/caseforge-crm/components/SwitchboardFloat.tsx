"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { SCRIPT } from "@/lib/switchboard";
import { BoxButtons, boxProps, type BoxControls, type BoxState } from "./SwitchboardBox";
import { SWITCHBOARD_EVENT } from "./SwitchboardLauncher";
import { SwitchboardPrices } from "./SwitchboardPrices";
import { SwitchboardSay, SwitchboardScript } from "./SwitchboardScript";

type Name = "script" | "switchboard" | "prices";
type Boxes = Record<Name, BoxState>;

const FRESH: BoxState = { folded: false, pinned: false, closed: false, dx: 0, dy: 0, z: 0 };

const START: { x: number; y: number; linked: boolean; from: { x: number; y: number } | null; boxes: Boxes } = { x: 0, y: 0, linked: true, from: null, boxes: { script: FRESH, switchboard: FRESH, prices: FRESH } };

const each = (boxes: Boxes, to: (b: BoxState) => BoxState): Boxes => ({ script: to(boxes.script), switchboard: to(boxes.switchboard), prices: to(boxes.prices) });

export function SwitchboardFloat() {
  const [open, setOpen] = useState(false);
  const [layout, setLayout] = useState(START);
  const [selected, setSelected] = useState<string>(SCRIPT.start);
  const box = useRef<HTMLElement>(null);
  const anyClosed = Object.values(layout.boxes).some((b) => b.closed);

  useEffect(() => {
    const toggle = () => {
      if (open && anyClosed) setLayout((l) => ({ ...l, boxes: each(l.boxes, (b) => ({ ...b, closed: false })) }));
      else setOpen(!open);
    };
    window.addEventListener(SWITCHBOARD_EVENT, toggle);
    return () => window.removeEventListener(SWITCHBOARD_EVENT, toggle);
  }, [open, anyClosed]);

  useLayoutEffect(() => {
    if (!open || !box.current) return;
    const r = box.current.getBoundingClientRect();
    setLayout({ ...START, x: Math.max(0, (window.innerWidth - r.width) / 2), y: Math.max(0, (window.innerHeight - r.height) / 2) });
    setSelected(SCRIPT.start);
  }, [open]);

  if (!open) return null;

  const change = (name: Name, to: Partial<BoxState>) => setLayout((l) => ({ ...l, boxes: { ...l.boxes, [name]: { ...l.boxes[name], ...to } } }));

  const raise = (name: Name) => setLayout((l) => {
    const top = Math.max(...Object.values(l.boxes).map((b) => b.z));
    return top > 0 && l.boxes[name].z === top ? l : { ...l, boxes: { ...l.boxes, [name]: { ...l.boxes[name], z: top + 1 } } };
  });

  const controls = (name: Name): BoxControls => {
    const state = layout.boxes[name];
    return {
      state,
      fold: () => change(name, { folded: !state.folded }),
      pin: () => { change(name, { pinned: !state.pinned }); raise(name); },
      raise: () => raise(name),
      close: () => {
        change(name, { closed: true });
        if (Object.entries(layout.boxes).every(([n, b]) => n === name || b.closed)) setOpen(false);
      },
      linked: layout.linked,
      link: () => setLayout((l) => ({ ...l, linked: !l.linked })),
      drag: {
        onPointerDown: (e) => {
          if (state.pinned || (e.target as HTMLElement).closest("button")) return;
          const from = { x: e.clientX, y: e.clientY };
          e.currentTarget.setPointerCapture(e.pointerId);
          setLayout((l) => ({ ...l, from }));
        },
        onPointerMove: (e) => {

          const now = { x: Math.min(Math.max(0, e.clientX), window.innerWidth), y: Math.min(Math.max(0, e.clientY), window.innerHeight) };
          setLayout((l) => {
            if (!l.from) return l;
            const mx = now.x - l.from.x, my = now.y - l.from.y;
            if (!l.linked) {
              const b = l.boxes[name];
              return { ...l, from: now, boxes: { ...l.boxes, [name]: { ...b, dx: b.dx + mx, dy: b.dy + my } } };
            }

            return { ...l, from: now, x: l.x + mx, y: l.y + my, boxes: each(l.boxes, (b) => (b.pinned ? { ...b, dx: b.dx - mx, dy: b.dy - my } : b)) };
          });
        },
        onPointerUp: () => setLayout((l) => ({ ...l, from: null })),
      },
    };
  };

  const chart = controls("switchboard");
  return (
    <aside ref={box} className="switchboard-float" style={{ left: layout.x, top: layout.y }} aria-label="Switchboard call flowchart">
      <SwitchboardSay selected={selected} controls={controls("script")} />
      <div {...boxProps("switchboard-float-main", chart)}>
        <header className="switchboard-float-head" {...chart.drag}>
          <strong>Switchboard</strong>
          <BoxButtons name="switchboard" controls={chart} />
        </header>
        <div className="switchboard-float-body" hidden={chart.state.folded}>
          <SwitchboardScript selected={selected} onSelect={setSelected} />
        </div>
      </div>
      <SwitchboardPrices controls={controls("prices")} />
    </aside>
  );
}
