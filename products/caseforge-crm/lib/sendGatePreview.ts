
export interface EmailPreview {
  key: string;
  label: string;
  found: boolean;
  made: string;
  sent: boolean;
  subject: string;
  to: string[];
  attachments: string[];
  html: string;

  sample: boolean;
  version: string;
  versions: { id: string; label: string }[];
}

const escape = (text: string) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

function when(made: string): string {
  const at = new Date(made);
  return Number.isNaN(at.getTime()) ? "" : at.toLocaleString("en-GB", { day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "Europe/London" });
}

function versionLinks(email: EmailPreview): string {
  const links = email.versions.map(({ id, label }) =>
    id === email.version
      ? `<b>${escape(label)}</b>`
      : `<a target="_self" href="?key=${encodeURIComponent(email.key)}&amp;version=${encodeURIComponent(id)}">${escape(label)}</a>`,
  );
  return `<p class="cf-preview-versions">${links.join("")}</p>`;
}

export function previewPage(email: EmailPreview | null): string {
  let body: string;
  if (!email) body = "<p>The email could not be read just now. Try again shortly.</p>";
  else if (!email.found) body = "<p>There is no email of this kind in the mailbox to show yet.</p>";
  else {
    const rows: [string, string][] = [
      email.sample ? ["Shown", "As it goes out now, for a made-up client"] : [email.sent ? "Sent" : "Drafted, not sent", when(email.made)],
      ["To", email.to.join(", ")],
      ["Subject", email.subject],
      ["Attached", email.attachments.join(", ") || "Nothing"],
    ];
    const head = rows.map(([name, value]) => `<tr><th>${escape(name)}</th><td>${escape(value)}</td></tr>`).join("");
    body = `<table class="cf-preview-head">${head}</table>${email.html}`;
  }
  if (email && email.versions.length > 1) body = versionLinks(email) + body;
  return `<!doctype html><html lang="en-GB"><head><meta charset="utf-8"><base target="_blank"><title>${escape(email?.label ?? "Email")}</title><style>
body{margin:0;padding:16px;background:#fff;color:#1e2939;font:15px/1.5 Calibri,Arial,sans-serif;overflow-wrap:anywhere}
img{max-width:100%;height:auto}
.cf-preview-versions{display:flex;flex-wrap:wrap;gap:6px 14px;margin:0 0 12px;font-size:13px}
.cf-preview-versions a{color:#1447e6}
.cf-preview-head{width:100%;margin:0 0 16px;border-bottom:1px solid #d1d5dc;border-collapse:collapse;font-size:13px}
.cf-preview-head th{width:8em;padding:2px 12px 2px 0;text-align:left;vertical-align:top;font-weight:400;color:#4a5565}
.cf-preview-head td{padding:2px 0}
</style></head><body>${body}</body></html>`;
}
