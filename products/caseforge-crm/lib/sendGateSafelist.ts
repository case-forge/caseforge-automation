
export interface SafelistItem {
  key: string;
  label: string;
  tip: string;
  trigger: "auto" | "press";
  ticked: boolean;
  has_rule: boolean;
  live: boolean;
  state: "live" | "waiting" | "no_rule" | "off";
}

export interface SafelistView {
  items: SafelistItem[];
  audit: Array<Record<string, string>>;
}

export function toggled(view: SafelistView, key: string): string[] {
  const on = new Set(view.items.filter((i) => i.ticked).map((i) => i.key));
  if (on.has(key)) on.delete(key);
  else if (view.items.some((i) => i.key === key)) on.add(key);
  return view.items.filter((i) => on.has(i.key)).map((i) => i.key);
}

export function stateNote(item: SafelistItem): string {
  if (!item.ticked) return "";
  if (item.state === "waiting") return "Waiting for the gate's next deploy";
  if (item.state === "no_rule") return "The gate has no rule for this yet, so it stays a draft";
  return "";
}

export function auditLine(row: Record<string, string>): string {
  return [row.at, row.who, row.summary].filter((part) => typeof part === "string" && part !== "").join(" · ");
}

export type SafelistLoad = { state: "ok"; view: SafelistView } | { state: "error" };

const isView = (body: unknown): body is SafelistView => !!body && typeof body === "object" && Array.isArray((body as SafelistView).items) && Array.isArray((body as SafelistView).audit);

export async function loadSafelist(fetcher: typeof fetch = fetch): Promise<SafelistLoad> {
  try {
    const res = await fetcher("/api/settings/send-gate-safelist", { cache: "no-store" });
    if (!res.ok) return { state: "error" };
    const body = await res.json();
    return isView(body) ? { state: "ok", view: body } : { state: "error" };
  } catch {
    return { state: "error" };
  }
}

export type SafelistSave = { ok: true; view: SafelistView } | { ok: false; message: string };

export async function saveSafelist(ticked: string[], fetcher: typeof fetch = fetch): Promise<SafelistSave> {
  const generic = "The change could not be saved.";
  try {
    const res = await fetcher("/api/settings/send-gate-safelist", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ticked }),
    });
    const answer = await res.json().catch(() => null);
    if (res.ok && isView(answer)) return { ok: true, view: answer };
    const message = typeof answer?.error === "string" ? answer.error : typeof answer?.detail === "string" ? answer.detail : generic;
    return { ok: false, message };
  } catch {
    return { ok: false, message: generic };
  }
}

export const previewHref = (key: string) => `/api/settings/send-gate-safelist/preview?key=${encodeURIComponent(key)}`;
