"use client";

import { OUTAGE_LOGOS } from "@/lib/outageLogos";
import { LINE_ICONS, PRESETS, SERVICES, capabilityResults, isDown, layout, telegramCards, wiring, type LiveDown, type Placed } from "@/lib/outageMap";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import type { MouseEvent, PointerEvent, RefObject } from "react";
import { IconZoomIn, IconZoomOut } from "./icons";

const PLACED: Placed[] = layout();
const POS: Record<string, Placed> = Object.fromEntries(PLACED.map((s) => [s.id, s]));
const WIRES = wiring();

function radius(s: Placed): number {
  return s.ring === 0 ? 62 : s.ring === 1 ? 18 : 20;
}

function Node({ s, off, onToggle }: { s: Placed; off: ReadonlySet<string>; onToggle: (id: string) => void }) {
  const down = off.has(s.id);
  const dead = isDown(s.id, off);
  const r = radius(s);
  const size = s.ring === 0 ? 26 : s.ring === 1 ? 18 : 20;
  const iy = s.ring === 0 ? -34 : 0;
  const line = s.line !== undefined;
  const d = line ? LINE_ICONS[s.line as string] : OUTAGE_LOGOS[s.logo as string];
  const cls = ["outage-node", s.ring === 0 ? "outage-node--hub" : "", dead ? "outage-node--down" : ""].join(" ").trim();
  const state = down ? "down" : dead ? "down because of something it needs" : "running";
  return (
    <g
      className={cls}
      transform={`translate(${s.x},${s.y})`}
      tabIndex={0}
      role="button"
      aria-pressed={down}
      aria-label={`${s.name}${s.sub ? `, ${s.sub}` : ""}: ${state}. Activate to take it ${down ? "back up" : "down"}.`}
      onClick={() => onToggle(s.id)}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onToggle(s.id);
        }
      }}
    >
      { }
      <circle className="outage-underlay" r={r} />
      <circle r={r} />
      <path className={line ? "outage-icon outage-icon--line" : "outage-icon"} d={d} transform={`translate(${-size / 2},${iy - size / 2}) scale(${size / 24})`} />
      <text y={s.ring === 0 ? 10 : r + 16}>{s.name}</text>
      {s.sub && (
        <text className="outage-sub" y={s.ring === 0 ? 27 : r + 30}>
          {s.sub}
        </text>
      )}
    </g>
  );
}

const ZOOM_STEPS = [1, 1.5, 2, 3, 4];

const DRAG_SLOP = 4;

function useDragToPan(frame: RefObject<HTMLDivElement | null>) {
  const from = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
  const dragged = useRef(false);
  const [dragging, setDragging] = useState(false);
  const end = () => {
    from.current = null;
    setDragging(false);
  };
  return {
    dragging,
    handlers: {
      onPointerDown: (e: PointerEvent) => {
        dragged.current = false;
        const el = frame.current;
        if (el && e.pointerType === "mouse" && e.button === 0) from.current = { x: e.clientX, y: e.clientY, left: el.scrollLeft, top: el.scrollTop };
      },
      onPointerMove: (e: PointerEvent) => {
        const start = from.current;
        const el = frame.current;
        if (!start || !el) return;
        const dx = e.clientX - start.x;
        const dy = e.clientY - start.y;
        if (!dragged.current) {
          if (Math.hypot(dx, dy) < DRAG_SLOP) return;
          dragged.current = true;
          setDragging(true);
          el.setPointerCapture(e.pointerId);
        }
        el.scrollLeft = start.left - dx;
        el.scrollTop = start.top - dy;
      },
      onPointerUp: end,
      onPointerCancel: end,
      onClickCapture: (e: MouseEvent) => {
        if (!dragged.current) return;
        dragged.current = false;
        e.stopPropagation();
      },
    },
  };
}

function MapPicture({ off, onToggle }: { off: ReadonlySet<string>; onToggle: (id: string) => void }) {
  const [step, setStep] = useState(0);
  const zoom = ZOOM_STEPS[step];
  const frame = useRef<HTMLDivElement>(null);
  const shown = useRef(zoom);
  const pan = useDragToPan(frame);
  useLayoutEffect(() => {
    const el = frame.current;
    if (!el) return;
    const ratio = zoom / shown.current;
    shown.current = zoom;
    el.scrollLeft = (el.scrollLeft + el.clientWidth / 2) * ratio - el.clientWidth / 2;
    el.scrollTop = (el.scrollTop + el.clientHeight / 2) * ratio - el.clientHeight / 2;
  }, [zoom]);
  return (
    <>
      <div className="outage-panel-head">
        <h3 className="outage-subhead">Service map</h3>
        <div className="outage-zoombar">
          <button type="button" className="cf-btn cf-btn--icon" aria-label="Zoom out" title="Zoom out" disabled={step === 0} onClick={() => setStep(step - 1)}>
            <IconZoomOut aria-hidden="true" />
          </button>
          <output className="outage-zoomlevel" aria-live="polite">{zoom * 100}%</output>
          <button type="button" className="cf-btn cf-btn--icon" aria-label="Zoom in" title="Zoom in" disabled={step === ZOOM_STEPS.length - 1} onClick={() => setStep(step + 1)}>
            <IconZoomIn aria-hidden="true" />
          </button>
        </div>
      </div>
      <div ref={frame} className={["outage-frame", zoom > 1 ? "outage-frame--pan" : "", pan.dragging ? "outage-frame--dragging" : ""].join(" ").trim()} {...(zoom > 1 ? pan.handlers : {})}>
        <svg viewBox="-400 -385 800 770" role="group" aria-label="Service map" className="outage-svg" style={{ width: `${zoom * 100}%` }}>
          {WIRES.map(({ from, to, soft }) => (
            <line
              key={`${from}-${to}`}
              className={["outage-wire", soft ? "outage-wire--soft" : "", isDown(from, off) || isDown(to, off) ? "outage-wire--cut" : ""].join(" ").trim()}
              x1={POS[from].x}
              y1={POS[from].y}
              x2={POS[to].x}
              y2={POS[to].y}
            />
          ))}
          {PLACED.map((s) => (
            <Node key={s.id} s={s} off={off} onToggle={onToggle} />
          ))}
        </svg>
      </div>
      <p className="outage-legend">
        <span className="outage-key">Running</span>
        <span className="outage-key outage-key--down">Down</span>
        <span className="outage-line">Cannot work without it</span>
        <span className="outage-line outage-line--soft">Carries on without it, with less</span>
      </p>
    </>
  );
}

export function OutageMap({ live }: { live: LiveDown }) {
  const [off, setOff] = useState<ReadonlySet<string>>(() => new Set(live.ids));
  const results = useMemo(() => capabilityResults(off), [off]);
  const cards = useMemo(() => telegramCards(off), [off]);
  const stops = results.filter((r) => r.state === "bad").length;
  const limited = results.filter((r) => r.state === "warn").length;
  const toggle = (id: string) =>
    setOff((prev) => {
      const next = new Set(prev);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  return (
    <section aria-label="What stops when a service goes down" className="outage">
      <h2 className="system-health-heading">What stops when a service goes down</h2>
      <p className="system-health-muted">
        Click any service to take it down and see what the firm loses, what keeps working and what reaches your Telegram. The wiring is entered by hand from the
        repository and shows what depends on what. A service is switched off for you only when its provider declares an outage or the production box&rsquo;s own checks find it failing, and the reason is shown.
      </p>
      {live.ids.length > 0 && (
        <ul className="outage-live" role="status">
          {live.ids.map((id) => (
            <li key={id}>
              <strong>{SERVICES.find((s) => s.id === id)?.name ?? id}</strong>: {live.reasons[id]}
            </li>
          ))}
        </ul>
      )}
      <div className="outage-presets">
        {PRESETS.map(([label, ids]) => (
          <button key={label} type="button" className="cf-btn cf-btn--secondary" onClick={() => setOff(new Set(ids))}>
            {label}
          </button>
        ))}
        <button type="button" className="cf-btn cf-btn--secondary" onClick={() => setOff(new Set())}>
          Everything running
        </button>
        {live.ids.length > 0 && (
          <button type="button" className="cf-btn cf-btn--secondary" onClick={() => setOff(new Set(live.ids))}>
            Back to live
          </button>
        )}
      </div>
      <div className="outage-cols">
        <div className="outage-side">
          <div className="outage-panel">
            <MapPicture off={off} onToggle={toggle} />
          </div>
          <div className="outage-panel">
            <h3 className="outage-subhead">What reaches your Telegram</h3>
            {cards.map((c) => (
              <div key={`${c.bot}-${c.routeText}`} className="outage-alert">
                <div className="outage-alert-head">
                  <span className="outage-bot">{c.bot}</span>
                  <span className={`outage-route outage-route--${c.route}`}>{c.routeText}</span>
                </div>
                {c.text && <pre className="outage-tg">{c.text}</pre>}
              </div>
            ))}
            <p className="system-health-muted">
              A page reaches your phone at once, at any hour; a digest waits for the one morning message. Alerts name what stops, never a client.
            </p>
          </div>
        </div>
        <div className="outage-side">
          <div className="outage-panel">
            <h3 className="outage-subhead">{off.size ? `What the firm can do: ${stops} stopped, ${limited} limited` : "What the firm can do"}</h3>
            <ul className="outage-caps" aria-live="polite">
              {results.map((r) => (
                <li key={r.cap.name}>
                  <span className={`outage-pill outage-pill--${r.state}`}>{r.label}</span>
                  <div>
                    <div>{r.cap.name}</div>
                    {r.why && <div className="system-health-muted">{r.why}</div>}
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </div>
    </section>
  );
}
