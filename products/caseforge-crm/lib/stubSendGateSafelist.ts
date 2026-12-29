
import type { EmailPreview } from "./sendGatePreview";
import type { SafelistItem, SafelistView } from "./sendGateSafelist";

const ROWS: Array<Omit<SafelistItem, "ticked" | "state"> > = [
  { key: "new_client_pack", label: "New client forms pack", tip: "The new client's forms to sign, when New client is pressed.", trigger: "press", has_rule: true, live: true },
  { key: "statement_first", label: "First statement email", tip: "The client's first statement and Letter of Authority to sign.", trigger: "auto", has_rule: true, live: true },
  { key: "statement_signing", label: "Statement signing link", tip: "The client's approved statement to sign, after they approve it.", trigger: "auto", has_rule: true, live: true },
  { key: "statement_amended", label: "Amended statement", tip: "The client's amended statement to sign, after each round.", trigger: "auto", has_rule: true, live: true },
  { key: "signing_reminder", label: "Signing reminder", tip: "A client who has not signed, an hour or days later.", trigger: "auto", has_rule: true, live: true },
  { key: "statement_chase", label: "Statement reply chase", tip: "A client who has not replied about their statement.", trigger: "auto", has_rule: true, live: true },
  { key: "court_chaser", label: "Court update chaser", tip: "The court, at 8am, about an application with no reply.", trigger: "auto", has_rule: true, live: true },
  { key: "court_email", label: "Application to the court", tip: "The court, with the filed forms, once the statement is signed.", trigger: "auto", has_rule: false, live: false },
  { key: "client_papers", label: "Court papers to the client", tip: "The client, with the court's papers and hearing date.", trigger: "auto", has_rule: false, live: false },
  { key: "serve_papers", label: "Papers for personal service", tip: "The process server, with the court's papers to serve.", trigger: "auto", has_rule: false, live: false },
  { key: "serve_other", label: "Papers for another recipient", tip: "Another person added for service, with the court's papers.", trigger: "press", has_rule: false, live: false },
  { key: "book_counsel", label: "Request for counsel", tip: "Counsel's chambers, when the court lists a hearing.", trigger: "auto", has_rule: false, live: false },
  { key: "counsel_followup", label: "Counsel follow-up", tip: "Chambers, about a counsel request that has stalled.", trigger: "auto", has_rule: false, live: false },
  { key: "sos_to_court", label: "Statement of service to court", tip: "The court, with the statement of service.", trigger: "auto", has_rule: false, live: false },
  { key: "bundle_email", label: "Bundle to the court", tip: "The court, with the finished bundle, before the hearing.", trigger: "press", has_rule: false, live: false },
  { key: "brief_email", label: "Brief to counsel", tip: "Counsel's clerks, with the finished brief, before the hearing.", trigger: "press", has_rule: false, live: false },
  { key: "outcome_letter", label: "Outcome letter", tip: "The client, with a hearing's outcome, once the order is filed.", trigger: "auto", has_rule: false, live: false },
  { key: "ccl_pack", label: "Client care letter", tip: "The client, with the care letter to sign.", trigger: "auto", has_rule: false, live: false },
  { key: "legal_aid_declaration", label: "Legal aid declaration", tip: "The client, with the legal aid declaration to sign.", trigger: "press", has_rule: false, live: false },
  { key: "hearing_request", label: "Hearing request to the court", tip: "The court, asking to vacate or change a hearing.", trigger: "press", has_rule: false, live: false },
  { key: "task_email", label: "Email client from a task", tip: "The task's client, when Email client is pressed.", trigger: "press", has_rule: false, live: false },
  { key: "chat_draft", label: "Email drafted in chat", tip: "Whoever the chat assistant is asked to write to.", trigger: "press", has_rule: false, live: false },
  { key: "switchboard_reply", label: "Switchboard reply", tip: "A client's routine question, answered from our records.", trigger: "auto", has_rule: false, live: false },
];
let ticked = new Set(ROWS.filter((r) => r.live).map((r) => r.key));
let audit: Array<Record<string, string>> = [];

export function resetStubSendGateSafelist(): void {
  ticked = new Set(ROWS.filter((r) => r.live).map((r) => r.key));
  audit = [];
}

export function stubSendGateSafelist(): SafelistView {
  const items = ROWS.map((row) => {
    const isOn = ticked.has(row.key);
    const state: SafelistItem["state"] = !isOn ? "off" : !row.has_rule ? "no_rule" : row.live ? "live" : "waiting";
    return { ...row, ticked: isOn, state };
  });
  return { items, audit };
}

export function stubSaveSendGateSafelist(keys: string[], isAdmin: boolean): { ok: true; view: SafelistView } | { ok: false; status: number; message: string } {
  if (!isAdmin) return { ok: false, status: 403, message: "Only an administrator can change the safelist" };
  const unknown = keys.find((k) => !ROWS.some((r) => r.key === k));
  if (unknown) return { ok: false, status: 422, message: `${unknown} is not a kind of email on the list` };
  ticked = new Set(keys);
  audit = [...audit, { who: "stub", at: "now", summary: "Changed the safelist" }].slice(-10);
  return { ok: true, view: stubSendGateSafelist() };
}

export async function stubSendGatePreview(key: string, version = ""): Promise<EmailPreview> {
  const path = process.env.SEND_GATE_SAMPLES;
  let made: Array<Pick<EmailPreview, "to" | "subject" | "attachments" | "html" | "label">> = [];
  if (path) {
    const { readFile } = await import("node:fs/promises");
    made = (JSON.parse(await readFile(path, "utf8")) as Record<string, typeof made>)[key] ?? [];
  }
  const versions = [...made.map((m, i) => ({ id: String(i), label: m.label || "As it goes out now" })), { id: "real", label: "Last real one" }];
  const shown = version || versions[0].id;
  const label = ROWS.find((r) => r.key === key)?.label ?? "Email";
  const none = { key, label, found: false, made: "", sent: false, subject: "", to: [], attachments: [], html: "", sample: false, version: shown, versions };
  const sample = made[Number(shown)];
  return sample ? { ...none, ...sample, label, found: true, sample: true } : none;
}
