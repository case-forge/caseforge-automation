"use client";

import type { CSSProperties, HTMLAttributes } from "react";
import { IconChain, IconClose, IconMinus, IconPin, IconPlus } from "./icons";

export interface BoxState { folded: boolean; pinned: boolean; closed: boolean; dx: number; dy: number; z: number }
export interface BoxControls {
  state: BoxState;

  linked: boolean;
  link: () => void;
  drag: HTMLAttributes<HTMLElement>;
  fold: () => void;
  pin: () => void;
  close: () => void;
  raise: () => void;
}

export function boxProps(base: string, { state, raise }: BoxControls): { className: string; style: CSSProperties; onPointerDownCapture: () => void } {
  const flags = [state.folded && "is-folded", state.pinned && "is-pinned", state.closed && "is-closed"].filter(Boolean);
  return {
    className: [base, ...flags].join(" "),
    style: {
      zIndex: state.z,
      transform: state.dx || state.dy ? `translate(${state.dx}px, ${state.dy}px)` : undefined,
    },
    onPointerDownCapture: raise,
  };
}

export function BoxButtons({ name, controls }: { name: string; controls: BoxControls }) {
  const { folded, pinned } = controls.state;
  return (
    <span className="sb-box-buttons">
      <button type="button" className="cf-btn cf-btn--small" onClick={controls.link} aria-pressed={controls.linked} aria-label={`Link boxes (${name})`} title={controls.linked ? "Linked: drag one to move all. Press to unlink" : "Unlinked: each moves on its own. Press to link"}>
        <IconChain linked={controls.linked} aria-hidden="true" />
      </button>
      <button type="button" className="cf-btn cf-btn--small" onClick={controls.fold} aria-expanded={!folded} aria-label={`${folded ? "Show" : "Minimise"} ${name}`} title={folded ? "Show" : "Minimise"}>
        {folded ? <IconPlus aria-hidden="true" /> : <IconMinus aria-hidden="true" />}
      </button>
      <button type="button" className="cf-btn cf-btn--small" onClick={controls.pin} aria-pressed={pinned} aria-label={`Pin ${name}`} title={pinned ? "Unpin" : "Pin in place"}>
        <IconPin filled={pinned} aria-hidden="true" />
      </button>
      <button type="button" className="cf-btn cf-btn--small" onClick={controls.close} aria-label={`Close ${name}`} title="Close">
        <IconClose aria-hidden="true" />
      </button>
    </span>
  );
}
