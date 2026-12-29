
const report = (n: number, kind: string, page: string, note: string) => ({
  report_id: String(n).repeat(32), kind, note, reporter: "worker@example.test", page, created_utc: `2026-12-1${n}T09:30:00Z`,
  status: "open", done_by: "", done_utc: "", picture: `2026121${n}T093000Z-${String(n).repeat(6)}.png`,
});

export const STUB_OPEN_REPORTS = [
  report(2, "bug", "/status-board", "This client has dropped out and should not be on the board."),
  report(1, "feature", "/calendar", "Show the court's phone number on the hearing."),
];
