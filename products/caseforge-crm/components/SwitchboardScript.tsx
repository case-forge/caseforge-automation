"use client";

import { useLayoutEffect, useRef, useState } from "react";
import { CHART, SCRIPT, chartTree, greeting, layoutChart, sayFor, wrapLabel } from "@/lib/switchboard";
import type { Placed } from "@/lib/switchboard";
import { BoxButtons, boxProps, type BoxControls } from "./SwitchboardBox";

const TREE = chartTree();
const LAYOUT = layoutChart(TREE);

function Shape({ p, label, cls }: { p: Placed; label: string[]; cls: string }) {
  const { nodeW: w, nodeH: h } = CHART;
  const s = p.node.step;
  const question = !!s.options;
  const lines = [...label, ...(s.outcome ? [`[${s.outcome}]`] : [])];
  return (
    <g className={cls}>
      {question ? (
        <polygon points={`${p.x},${p.y - h / 2 - 8} ${p.x + w / 2 + 8},${p.y} ${p.x},${p.y + h / 2 + 8} ${p.x - w / 2 - 8},${p.y}`} />
      ) : (
        <rect x={p.x - w / 2} y={p.y - h / 2} width={w} height={h} rx={s.end ? 10 : h / 2} />
      )}
      <text textAnchor="middle" x={p.x} y={p.y - ((lines.length - 1) * 7) + 4}>
        {lines.map((l, i) => (
          <tspan key={i} x={p.x} dy={i === 0 ? 0 : 14}>{l}</tspan>
        ))}
      </text>
    </g>
  );
}

export function SwitchboardSay({ selected, controls }: { selected: string; controls: BoxControls }) {
  const [now] = useState(() => new Date());
  const step = SCRIPT.steps[selected];
  return (
    <aside {...boxProps("switchboard-say-box", controls)} aria-label="Call script">
      <header className="switchboard-say-head" {...controls.drag}>
        <strong>Script</strong>
        <BoxButtons name="script" controls={controls} />
      </header>
      <div className="switchboard-say-body" aria-live="polite" hidden={controls.state.folded}>
        <p className="switchboard-say">{sayFor(step, now)}</p>
        {step.hint && <p className="switchboard-hint">{step.hint}</p>}
      </div>
    </aside>
  );
}

export function SwitchboardScript({ selected, onSelect }: { selected: string; onSelect: (id: string) => void }) {
  const [zoom, setZoom] = useState(0.85);
  const [now] = useState(() => new Date());

  const pan = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
  const scroller = useRef<HTMLDivElement>(null);

  const centre = () => {
    const el = scroller.current;
    if (!el) return;
    el.scrollLeft = LAYOUT.placed[0].x * zoom - el.clientWidth / 2;
    el.scrollTop = 0;
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useLayoutEffect(centre, []);
  const lit = new Set<string>();
  const sel = LAYOUT.placed.find((p) => p.node.id === selected);
  for (let q = sel; q; q = q.parent) lit.add(q.node.id + ":" + (q.node.edge ?? ""));

  return (
    <section className="switchboard">
      <div className="sb-zoom">
        <button type="button" className="cf-btn cf-btn--small" onClick={centre}>Centre</button>
        <button type="button" className="cf-btn cf-btn--small" onClick={() => setZoom((z) => Math.max(0.4, +(z - 0.1).toFixed(1)))} aria-label="Zoom out">–</button>
        <button type="button" className="cf-btn cf-btn--small" onClick={() => setZoom((z) => Math.min(1.6, +(z + 0.1).toFixed(1)))} aria-label="Zoom in">+</button>
      </div>
      <div
        className="sb-scroll"
        ref={scroller}
        onPointerDown={(e) => { if (e.pointerType === "mouse" && e.button === 0) pan.current = { x: e.clientX, y: e.clientY, left: e.currentTarget.scrollLeft, top: e.currentTarget.scrollTop }; }}
        onPointerMove={(e) => {
          const from = pan.current;
          if (!from) return;
          if (!(e.buttons & 1)) { pan.current = null; return; }
          const dx = e.clientX - from.x, dy = e.clientY - from.y;
          if (!e.currentTarget.hasPointerCapture(e.pointerId)) {
            if (Math.hypot(dx, dy) < 5) return;
            e.currentTarget.setPointerCapture(e.pointerId);
          }
          e.currentTarget.scrollLeft = from.left - dx;
          e.currentTarget.scrollTop = from.top - dy;
        }}
        onPointerUp={() => { pan.current = null; }}
      >
        <svg className="sb-chart" width={LAYOUT.width * zoom} height={LAYOUT.height * zoom} viewBox={`0 0 ${LAYOUT.width} ${LAYOUT.height}`} role="group" aria-label="Call flowchart">
          <defs>
            <marker id="sb-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
              <path d="M0 0L10 5L0 10z" fill="currentColor" />
            </marker>
          </defs>
          {LAYOUT.placed.filter((p) => p.parent).map((p) => {
            const a = p.parent!;
            const top = a.node.step.options ? CHART.nodeH / 2 + 8 : CHART.nodeH / 2;
            const bottom = p.node.step.options ? CHART.nodeH / 2 + 8 : CHART.nodeH / 2;
            const midY = a.y + top + (p.y - bottom - (a.y + top)) / 2;
            const on = lit.has(p.node.id + ":" + (p.node.edge ?? ""));
            return (
              <g key={p.node.id + ":" + (p.node.edge ?? "")} className={on ? "sb-link sb-link--on" : "sb-link"}>
                <path d={`M${a.x} ${a.y + top} V${midY} H${p.x} V${p.y - bottom}`} fill="none" markerEnd="url(#sb-arrow)" />
                {p.node.edge && (
                  <text x={p.x} y={midY + 14} textAnchor="middle" className="sb-edge-label">{p.node.edge}</text>
                )}
              </g>
            );
          })}
          {LAYOUT.placed.map((p) => {
            const s = p.node.step;
            const text = (s.greet ? [greeting(now) + ",", ...wrapLabel(s.short, 20)] : wrapLabel(s.short, 20));
            const key = p.node.id + ":" + (p.node.edge ?? "");
            const cls = `sb-shape${s.end ? " sb-shape--end" : ""}${p.node.id === selected ? " sb-shape--sel" : lit.has(key) ? " sb-shape--lit" : ""}`;
            return (
              <g key={key} onClick={() => onSelect(p.node.id)} style={{ cursor: "pointer" }} role="button" tabIndex={0}
                 onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") onSelect(p.node.id); }} aria-label={s.short}>
                <Shape p={p} label={text} cls={cls} />
              </g>
            );
          })}
        </svg>
      </div>
    </section>
  );
}
