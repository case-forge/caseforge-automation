
import { clampPosition, demoWindows, headerBottom, startingBox, viewportWidth } from "./demoWindows";
import type { DemoWindowId } from "./demoWindows";
import { windowPins } from "./windowPins";

export function attachDrag(handle: HTMLElement, id: string): () => void {
  let drag: { px: number; py: number; x: number; y: number; w: number } | null = null;
  const viewport = () => ({ w: viewportWidth(), h: window.innerHeight, top: headerBottom() });
  const down = (event: PointerEvent) => {
    const win = demoWindows.get().find((w) => w.id === id);
    if (!win || windowPins.isPinned(id) || (event.target as Element).closest("button, select, input, a, label")) return;
    handle.setPointerCapture(event.pointerId);
    drag = { px: event.clientX, py: event.clientY, x: win.x, y: win.y, w: win.w };
    demoWindows.focus(id);
  };
  const move = (event: PointerEvent) => {

    if (event.buttons === 0) drag = null;
    if (drag) demoWindows.patch(id, clampPosition(drag.x + event.clientX - drag.px, drag.y + event.clientY - drag.py, drag.w, viewport()));
  };
  const up = () => {
    drag = null;
  };

  const reset = (event: MouseEvent) => {
    if (windowPins.isPinned(id) || (event.target as Element).closest("button, select, input, a, label")) return;
    demoWindows.patch(id, startingBox(id as DemoWindowId, viewport()));
  };
  handle.addEventListener("dblclick", reset);
  handle.addEventListener("pointerdown", down);
  handle.addEventListener("pointermove", move);
  handle.addEventListener("pointerup", up);
  handle.addEventListener("pointercancel", up);
  return () => {
    handle.removeEventListener("dblclick", reset);
    handle.removeEventListener("pointerdown", down);
    handle.removeEventListener("pointermove", move);
    handle.removeEventListener("pointerup", up);
    handle.removeEventListener("pointercancel", up);
  };
}

export function attachHeadingChrome(heading: HTMLElement, id: string): { host: HTMLElement; stop: () => void } {
  const host = document.createElement("span");
  host.className = "fw-actions-host";
  heading.appendChild(host);
  heading.classList.add("demo-handle");
  const stopDrag = attachDrag(heading, id);
  return {
    host,
    stop: () => {
      stopDrag();
      host.remove();
      heading.classList.remove("demo-handle");
    },
  };
}
