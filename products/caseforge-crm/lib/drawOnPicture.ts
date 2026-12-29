
export type Tool = "pen" | "highlighter";
export type Mark = { tool: Tool; points: [number, number][] };

const STYLE: Record<Tool, { colour: string; alpha: number; width: number }> = {
  pen: { colour: "#e7000b", alpha: 1, width: 0.004 },
  highlighter: { colour: "#ffdf20", alpha: 0.45, width: 0.022 },
};

export function pointOn(box: { left: number; top: number; width: number; height: number }, x: number, y: number): [number, number] {
  const part = (value: number, size: number) => (size > 0 ? Math.min(1, Math.max(0, value / size)) : 0);
  return [part(x - box.left, box.width), part(y - box.top, box.height)];
}

export function drawMarks(ctx: CanvasRenderingContext2D, marks: readonly Mark[], width: number, height: number): void {
  for (const { tool, points } of marks) {
    const { colour, alpha, width: thickness } = STYLE[tool];
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = colour;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    ctx.lineWidth = Math.max(2, width * thickness);
    ctx.beginPath();
    points.forEach(([x, y], i) => (i === 0 ? ctx.moveTo(x * width, y * height) : ctx.lineTo(x * width, y * height)));
    if (points.length === 1) ctx.lineTo(points[0][0] * width + 0.1, points[0][1] * height);
    ctx.stroke();
    ctx.restore();
  }
}

export async function withMarks(picture: string, marks: readonly Mark[]): Promise<string> {
  if (marks.length === 0) return picture;
  const image = new Image();
  image.src = picture;
  await image.decode();
  const canvas = document.createElement("canvas");
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("no canvas");
  ctx.drawImage(image, 0, 0);
  drawMarks(ctx, marks, canvas.width, canvas.height);
  return canvas.toDataURL("image/png");
}
