
const GONE = new Set([502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 527, 530]);

export const opensPage = (req) => req.method === "GET" && (req.headers.get("sec-fetch-dest") === "document" || (!req.headers.get("sec-fetch-dest") && (req.headers.get("accept") ?? "").includes("text/html")));

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const CSS = `:root{color-scheme:light dark;--bg:#eae5dc;--card:#fdfbf7;--fg:#1e2939;--muted:#4a5565;--line:rgba(97,72,38,.2);--accent:#00598a;--on:#fff}
@media(prefers-color-scheme:dark){:root{--bg:#0f172a;--card:#1e293b;--fg:#f1f5f9;--muted:#cbd5e1;--line:#475569;--accent:#7dd3fc;--on:#0f172a}}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;padding:1rem;background:var(--bg);color:var(--fg);font:17px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:34rem;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:1.6rem}h1{font-size:1.5rem;line-height:1.25;margin:0 0 .5rem}p{margin:.5rem 0}.muted{color:var(--muted);font-size:.93rem}
.btns{display:flex;flex-wrap:wrap;gap:.6rem;margin-top:1.2rem}a{display:inline-flex;align-items:center;min-height:2.75rem;padding:.5rem 1rem;border-radius:10px;border:1px solid var(--line);color:var(--fg);font-weight:600;text-decoration:none}a.main{background:var(--accent);color:var(--on);border-color:var(--accent)}a:focus-visible{outline:3px solid var(--accent);outline-offset:2px}`;

export function page({ staff, rescue, status, path }) {
  const title = staff ? "This isn't answering at the moment" : "This page isn't available at the moment";
  const body = staff
    ? `<p>The site you asked for is down, or its server is restarting. A restart takes about five minutes.</p><p>The rescue page shows what's working. An administrator can restart things there.</p>`
    : `<p>We're sorry. This is a problem on our side and usually lasts only a few minutes.</p><p>Please try again shortly. You can use the same link.</p>`;
  return `<!doctype html><html lang="en-GB"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>${title}</title><style>${CSS}</style></head><body><main><h1>${title}</h1>${body}<div class="btns">${staff && rescue ? `<a class="main" href="${esc(rescue)}">Open the rescue page</a>` : ""}<a${staff ? "" : ' class="main"'} href="${esc(path)}">Try again</a></div>${staff ? `<p class="muted">Error ${esc(status)}</p>` : ""}</main></body></html>`;
}

export async function handle(req, env, fetcher = fetch) {
  let res = null;
  try { res = await fetcher(req); } catch (e) { if (!opensPage(req)) throw e; }
  if (res && (!GONE.has(res.status) || !opensPage(req))) return res;
  const url = new URL(req.url), staff = String(env.STAFF_HOSTS ?? "").split(",").includes(url.hostname), status = res?.status ?? 502;
  await res?.body?.cancel();
  return new Response(page({ staff, rescue: env.RESCUE_URL, status, path: url.pathname + url.search }), {

    status: 503, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "retry-after": "120", "x-content-type-options": "nosniff", "referrer-policy": "no-referrer", "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" },
  });
}

export default { fetch(req, env, ctx) { ctx.passThroughOnException(); return handle(req, env); } };
