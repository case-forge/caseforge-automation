"use client";

import { usePopupZ } from "./popupStack";
import { useCallback, useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import { clampPosition, headerBottom, resizeBox, viewportWidth } from "@/lib/demoWindows";
import type { ResizeEdge } from "@/lib/demoWindows";
import { flightVector, minimisedTabs, useIsMinimised } from "@/lib/minimisedTabs";
import { windowPins, useWindowLayer } from "@/lib/windowPins";
import { clampBox, sameBox } from "@/lib/windowFit";
import { useViewportKey } from "@/lib/useViewportKey";

export type Box = { x: number; y: number; w: number; h: number };

export type FloatingBox = {

  windowRef: React.RefObject<HTMLElement | null>;
  style: React.CSSProperties | undefined;
  minimised: boolean;
  pinned: boolean;

  windowClass: string;

  windowAttrs: { "data-window-id": string };
  minimise: () => void;
  restore: () => void;

  barProps: {
    onPointerDown: (event: ReactPointerEvent<HTMLElement>) => void;
    onPointerMove: (event: ReactPointerEvent<HTMLElement>) => void;
    onPointerUp: (event: ReactPointerEvent<HTMLElement>) => void;
    onPointerCancel: (event: ReactPointerEvent<HTMLElement>) => void;
    onDoubleClick: (event: React.MouseEvent<HTMLElement>) => void;
  };

  gripProps: (edge: ResizeEdge) => {
    onPointerDown: (event: ReactPointerEvent<HTMLElement>) => void;
    onPointerMove: (event: ReactPointerEvent<HTMLElement>) => void;
    onPointerUp: () => void;
    onPointerCancel: () => void;
  };
};

export function useFloatingBox(id: string, title: string): FloatingBox {
  const windowRef = useRef<HTMLElement | null>(null);
  const [box, setBox] = useState<Box | null>(() => (typeof window === "undefined" ? null : windowPins.savedBox(id)));
  const { layer, pinned, zIndex: ownZ } = useWindowLayer(id);

  const stacked = usePopupZ(id);
  const zIndex = ownZ ?? (layer === "front" ? stacked : null);
  const minimised = useIsMinimised(id);
  const drag = useRef<{ px: number; py: number; box: Box } | null>(null);

  const [flight, setFlight] = useState<{ x: number; y: number } | null>(null);
  const grip = useRef<{ px: number; py: number; box: Box } | null>(null);

  const viewportKey = useViewportKey();
  useEffect(() => {
    if (!box || minimised) return;
    const fit = clampBox(box, { w: viewportWidth(), h: window.innerHeight, top: headerBottom() });
    if (!sameBox(fit, box)) setBox(fit);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [minimised, viewportKey, box === null]);

  useEffect(() => {
    if (box) windowPins.saveBox(id, box);
  }, [box, id]);

  useEffect(() => () => minimisedTabs.remove(id), [id]);

  const measure = useCallback((): Box => {
    const rect = windowRef.current?.getBoundingClientRect();
    return { x: rect?.left ?? 0, y: rect?.top ?? 0, w: rect?.width ?? 480, h: rect?.height ?? 400 };
  }, []);

  const interactive = (event: ReactPointerEvent<HTMLElement>) => !!(event.target as Element).closest("button, a, input, select, textarea");

  const barProps: FloatingBox["barProps"] = {
    onPointerDown(event) {
      if (windowPins.isPinned(id) || interactive(event) || (event.pointerType === "mouse" && event.button !== 0)) return;
      drag.current = { px: event.clientX, py: event.clientY, box: box ?? measure() };
      try {
        event.currentTarget.setPointerCapture(event.pointerId);
      } catch {

      }
    },
    onPointerMove(event) {
      const start = drag.current;
      if (!start) return;

      if (event.buttons === 0) {
        drag.current = null;
        return;
      }
      const vp = { w: viewportWidth(), h: window.innerHeight, top: headerBottom() };
      setBox({ ...start.box, ...clampPosition(start.box.x + event.clientX - start.px, start.box.y + event.clientY - start.py, start.box.w, vp) });
    },
    onPointerUp() {
      drag.current = null;
    },
    onPointerCancel() {
      drag.current = null;
    },

    onDoubleClick(event) {
      if (windowPins.isPinned(id)) return;
      if (interactive(event as unknown as ReactPointerEvent<HTMLElement>)) return;
      windowPins.clearBox(id);
      setBox(null);
    },
  };

  const gripProps: FloatingBox["gripProps"] = (edge) => ({
    onPointerDown(event) {
      event.stopPropagation();
      if (windowPins.isPinned(id)) return;
      try {
        event.currentTarget.setPointerCapture(event.pointerId);
      } catch {

      }
      grip.current = { px: event.clientX, py: event.clientY, box: box ?? measure() };
    },
    onPointerMove(event) {
      const g = grip.current;
      if (g) {

        const minW = windowRef.current ? parseFloat(getComputedStyle(windowRef.current).minWidth) || 0 : 0;
        setBox(resizeBox(edge, g.box, event.clientX - g.px, event.clientY - g.py, minW));
      }
    },
    onPointerUp() {
      grip.current = null;
    },
    onPointerCancel() {
      grip.current = null;
    },
  });

  const away = { ...(flight ? { "--away-x": `${flight.x}px`, "--away-y": `${flight.y}px` } : {}), ...(zIndex !== null ? { zIndex } : {}) } as React.CSSProperties;
  const style: React.CSSProperties = box ? { left: box.x, top: box.y, width: box.w, height: box.h, right: "auto", bottom: "auto", ...away } : away;

  return {
    windowRef,
    style,
    minimised,
    pinned,
    windowClass: `fw-layer-${layer}${pinned ? " fw-pinned" : ""}${minimised ? " fw-away" : ""}`,
    windowAttrs: { "data-window-id": id },
    minimise: () => {
      minimisedTabs.add(id, title);
      const rect = windowRef.current?.getBoundingClientRect();
      if (rect) setFlight(flightVector({ x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 }, window.innerHeight));
    },
    restore: () => minimisedTabs.remove(id),
    barProps,
    gripProps,
  };
}
