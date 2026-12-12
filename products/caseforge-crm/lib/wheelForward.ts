
export interface PaneSample { top: number; clientHeight: number; scrollHeight: number }

export const WHEEL_SLACK = 4;

export function canMove(p: PaneSample, deltaY: number, slack = WHEEL_SLACK): boolean {
  const room = p.scrollHeight - p.clientHeight;
  if (room <= slack) return false;
  if (deltaY > 0) return p.top < room - 1;
  if (deltaY < 0) return p.top > 0;
  return false;
}

export function firstPaneToMove(panes: PaneSample[], deltaY: number): number {
  return panes.findIndex((p) => canMove(p, deltaY));
}

export function wheelPixels(delta: number, mode: number, pageHeight: number): number {
  if (mode === 1) return delta * 16;
  if (mode === 2) return delta * pageHeight;
  return delta;
}
