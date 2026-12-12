"use client";

import { useCallback, useEffect, useRef, useState } from "react";

const STORAGE_KEY = "caseforge-client-viewer:results-pane-width";
const MIN_WIDTH = 260;
const MAX_WIDTH = 640;
const DEFAULT_WIDTH = 352;

function loadStoredWidth(key: string, fallback: number, min: number, max: number): number {
  if (typeof window === "undefined") return fallback;
  try {
    const raw = window.localStorage.getItem(key);
    const parsed = raw ? Number(raw) : NaN;
    return Number.isFinite(parsed) ? Math.min(max, Math.max(min, parsed)) : fallback;
  } catch {
    return fallback;
  }
}

export function usePaneWidth(key: string, fallback: number, min: number, max: number): [number, (next: number) => void] {
  const [width, setWidthState] = useState(fallback);

  useEffect(() => {
    setWidthState(loadStoredWidth(key, fallback, min, max));
  }, [key, fallback, min, max]);

  const setWidth = useCallback(
    (next: number) => {
      const clamped = Math.min(max, Math.max(min, next));
      setWidthState(clamped);
      try {
        window.localStorage.setItem(key, String(clamped));
      } catch {

      }
    },
    [key, min, max],
  );

  return [width, setWidth];
}

export function useResultsPaneWidth(): [number, (next: number) => void] {
  return usePaneWidth(STORAGE_KEY, DEFAULT_WIDTH, MIN_WIDTH, MAX_WIDTH);
}

export function ResizeHandle({
  width,
  onResize,
  min = MIN_WIDTH,
  max = MAX_WIDTH,
  label = "Resize the results and detail panels",
}: {
  width: number;
  onResize: (width: number) => void;
  min?: number;
  max?: number;
  label?: string;
}) {
  const dragStart = useRef<{ startX: number; startWidth: number } | null>(null);

  useEffect(() => {
    function handlePointerMove(e: PointerEvent) {
      if (!dragStart.current) return;
      onResize(dragStart.current.startWidth + (e.clientX - dragStart.current.startX));
    }
    function handlePointerUp() {
      dragStart.current = null;
    }
    window.addEventListener("pointermove", handlePointerMove);
    window.addEventListener("pointerup", handlePointerUp);
    return () => {
      window.removeEventListener("pointermove", handlePointerMove);
      window.removeEventListener("pointerup", handlePointerUp);
    };
  }, [onResize]);

  function handlePointerDown(e: React.PointerEvent) {
    dragStart.current = { startX: e.clientX, startWidth: width };
  }

  function handleKeyDown(e: React.KeyboardEvent) {
    if (e.key === "ArrowLeft") onResize(width - 16);
    else if (e.key === "ArrowRight") onResize(width + 16);
  }

  return (
    <div
      className="viewer-resize-handle"
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuemin={min}
      aria-valuemax={max}
      aria-valuenow={width}
      tabIndex={0}
      onPointerDown={handlePointerDown}
      onKeyDown={handleKeyDown}
    >
      <span className="viewer-resize-grip" aria-hidden="true">
        <span className="viewer-resize-arrow viewer-resize-arrow--left" />
        <span className="viewer-resize-line" />
        <span className="viewer-resize-arrow viewer-resize-arrow--right" />
      </span>
    </div>
  );
}
