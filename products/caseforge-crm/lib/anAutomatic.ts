import type { AttendanceNoteStatus } from "./types";

export function visibleNotes(items: readonly AttendanceNoteStatus[], hidePerusal: boolean, hidePreparation: boolean): AttendanceNoteStatus[] {
  return items.filter((item) => {
    if (!item.automatic || item.state === "failed") return true;
    if (item.kind === "perusal") return !hidePerusal;
    if (item.kind === "preparation") return !hidePreparation;
    return true;
  });
}

export function hasAutomaticNotes(items: readonly AttendanceNoteStatus[]): boolean {
  return items.some((item) => item.automatic && (item.kind === "perusal" || item.kind === "preparation"));
}
