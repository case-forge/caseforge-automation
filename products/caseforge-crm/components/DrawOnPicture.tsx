"use client";

import { useEffect, useRef, useState, type PointerEvent } from "react";
import { drawMarks, pointOn, type Mark, type Tool } from "@/lib/drawOnPicture";

const TOOLS: { id: Tool; label: string }[] = [
  { id: "pen", label: "Pen" },
  { id: "highlighter", label: "Highlighter" },
];

export function DrawOnPicture({ picture, marks, onMarks }: { picture: string; marks: Mark[]; onMarks: (marks: Mark[]) => void }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const drawing = useRef<Mark | null>(null);
  const [tool, setTool] = useState<Tool>("pen");
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);

  function paint(all: Mark[]) {
    const ctx = canvas.current?.getContext("2d");
    if (!ctx || !size) return;
    ctx.clearRect(0, 0, size.width, size.height);
    drawMarks(ctx, all, size.width, size.height);
  }
  useEffect(() => paint(marks));

  const at = (event: PointerEvent<HTMLCanvasElement>) => pointOn(event.currentTarget.getBoundingClientRect(), event.clientX, event.clientY);
  function start(event: PointerEvent<HTMLCanvasElement>) {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    drawing.current = { tool, points: [at(event)] };
    paint([...marks, drawing.current]);
  }
  function move(event: PointerEvent<HTMLCanvasElement>) {
    if (!drawing.current) return;
    drawing.current.points.push(at(event));
    paint([...marks, drawing.current]);
  }
  function end() {
    if (!drawing.current) return;
    const mark = drawing.current;
    drawing.current = null;
    onMarks([...marks, mark]);
  }

  return (
    <div className="bug-draw">
      <div className="bug-draw-tools" role="group" aria-label="Draw on the picture">
        {TOOLS.map(({ id, label }) => (
          <button key={id} type="button" className="cf-btn cf-btn--neutral" aria-pressed={tool === id} onClick={() => setTool(id)}>
            <span className={`bug-draw-swatch bug-draw-swatch--${id}`} aria-hidden="true" />
            {label}
          </button>
        ))}
        <button type="button" className="cf-btn cf-btn--neutral" disabled={marks.length === 0} onClick={() => onMarks(marks.slice(0, -1))}>
          Undo
        </button>
        <button type="button" className="cf-btn cf-btn--neutral" disabled={marks.length === 0} onClick={() => onMarks([])}>
          Clear
        </button>
      </div>
      <div className="bug-draw-picture">
        <img src={picture} alt="The page as it will be sent" onLoad={(event) => setSize({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })} />
        <canvas ref={canvas} width={size?.width ?? 1} height={size?.height ?? 1} onPointerDown={start} onPointerMove={move} onPointerUp={end} onPointerCancel={end} />
      </div>
    </div>
  );
}
