
export type OpenReport = { report_id: string; kind: string; note: string; reporter: string; page: string; created_utc: string };

export async function loadOpenReports(fetcher: typeof fetch = fetch): Promise<OpenReport[] | null> {
  try {
    const res = await fetcher("/api/bug-reports", { cache: "no-store" });
    if (!res.ok) return null;
    const body = (await res.json()) as { items?: unknown } | null;
    return Array.isArray(body?.items) ? (body.items as OpenReport[]) : null;
  } catch {
    return null;
  }
}

export async function markDone(reportId: string, fetcher: typeof fetch = fetch): Promise<boolean> {
  try {
    const res = await fetcher("/api/bug-reports/status", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ report_id: reportId, status: "done" }),
    });
    return res.ok;
  } catch {
    return false;
  }
}
