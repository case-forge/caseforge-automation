
import { formatBoardDay } from "./boardCompact";

export const HEARING_KEYS = ["client_informed", "papers_sent", "opponent_served", "counsel_booked", "bundle_sent", "brief_sent"] as const;
export type HearingKey = (typeof HEARING_KEYS)[number];

export interface HearingItem {
  matter_id: string;
  client_name: string;
  hearing_id: number;

  hearing_date: string;
  hearing_time: string;
  hearing_type: string;

  notice?: string;
  court: string;
  is_final: boolean;

  milestones: Record<HearingKey, string>;
}

export interface HearingsResponse {
  items: HearingItem[];

  in_review?: number;
}

export const HEARING_COLUMNS: readonly { key: HearingKey; label: string; title: string }[] = [
  { key: "client_informed", label: "Client Informed", title: "When the court's papers and the hearing date were sent to the client" },
  { key: "papers_sent", label: "Service Requested", title: "When the papers for this hearing were sent to referrer for personal service" },
  { key: "opponent_served", label: "Served", title: "When referrer's statement of service came back" },
  { key: "counsel_booked", label: "Counsel Booked", title: "When counsel was recorded on the hearing" },
  { key: "bundle_sent", label: "Bundle Sent", title: "When the hearing bundle was sent" },
  { key: "brief_sent", label: "Brief Sent", title: "When the brief to counsel was sent" },
];

export function hearingCell(value: string): string {
  if (!value) return "";
  return value === "yes" ? "Yes" : formatBoardDay(value);
}

export function hearingDay(date: string, now: Date = new Date()): string {
  const day = formatBoardDay(date);
  const year = date.slice(0, 4);
  return day && year !== String(now.getFullYear()) ? `${day} ${year}` : day;
}

const when = (h: HearingItem) => h.hearing_date + (h.hearing_time || "99:99");
const names = (a: string, b: string) => a.localeCompare(b, "en-GB", { numeric: true, sensitivity: "base" });

export interface HearingRow {
  matter_id: string;
  client_name: string;

  hearings: HearingItem[];
}

export type HearingSort = { by: "client" | "hearing"; dir: "asc" | "desc" };

export function hearingRows(items: readonly HearingItem[], sort: HearingSort = { by: "hearing", dir: "asc" }): HearingRow[] {
  const byMatter = new Map<string, HearingItem[]>();
  for (const item of items) byMatter.set(item.matter_id, [...(byMatter.get(item.matter_id) ?? []), item]);
  const rows = [...byMatter.values()].map((list) => {
    const hearings = list.sort((a, b) => when(a).localeCompare(when(b)) || a.hearing_id - b.hearing_id);
    return { matter_id: hearings[0].matter_id, client_name: hearings[0].client_name, hearings };
  });
  const sign = sort.dir === "asc" ? 1 : -1;
  return rows.sort((a, b) =>
    sort.by === "client" ? sign * names(a.client_name, b.client_name) : sign * when(a.hearings[0]).localeCompare(when(b.hearings[0])) || names(a.client_name, b.client_name),
  );
}

export function chosenHearing(row: HearingRow, chosen: number | undefined): HearingItem {
  return row.hearings.find((h) => h.hearing_id === chosen) ?? row.hearings[0];
}
