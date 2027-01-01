import { ACTIONS, RESTARTS } from "./logic.js";
import { MAP_CSS, drawMap } from "./map.js";

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const time = (ms) => new Date(ms).toLocaleString("en-GB", { timeZone: "Europe/London", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

const prose = (text) => String(text).trim().split(/\n\s*\n/).map((p) => `<p>${esc(p).replace(/^#{1,4} +(.+)$/gm, "<strong>$1</strong>").replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\n/g, "<br>")}</p>`).join("");
const WORD = { up: "Working", down: "Down", unknown: "Not known" };

const HEAD = {
  up: ["Everything is working", "If something still looks wrong on your screen, refresh the page first."],
  unsure: ["Working, but not everything has been checked", "Some parts haven't reported yet. Look again in a minute."],
  "part-down": ["Part of the system is down", ""],
  "reports-stopped": ["The server has stopped reporting, but it's still running", "One of its sites still answers from the internet, so a restart isn't the first thing to try. Check whether the CRM opens. If it does, this can wait for whoever looks after the system."],
  "server-down": ["The server isn't answering", "The CRM, signing and the status board are all down until it's back. Emails still arrive in Outlook as normal."],
};

const CSS = `
:root{color-scheme:light dark;--bg:#eae5dc;--card:#fdfbf7;--fg:#1e2939;--muted:#4a5565;--line:rgba(97,72,38,.2);--accent:#00598a;--on:#fff;--up:#006045;--down:#9f0712;--downbg:rgba(159,7,18,.09);--hit:#a65f00}
@media(prefers-color-scheme:dark){:root{--bg:#0f172a;--card:#1e293b;--fg:#f1f5f9;--muted:#cbd5e1;--line:#475569;--accent:#7dd3fc;--on:#0f172a;--up:#6ee7b7;--down:#fca5a5;--downbg:#450a0a;--hit:#fbbf24}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:17px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:46rem;margin:0 auto;padding:1.5rem 1rem 3rem}h1{font-size:1.7rem;line-height:1.2;margin:0 0 .3rem}h2{font-size:1.15rem;margin:2rem 0 .6rem}
p{margin:.3rem 0}.muted{color:var(--muted);font-size:.93rem}.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:1rem 1.1rem}
.bad{background:var(--downbg);border-color:var(--down)}ul{list-style:none;margin:0;padding:0}li{padding:.7rem 0;border-top:1px solid var(--line)}li:first-child{border-top:0}
.row{display:flex;justify-content:space-between;gap:1rem;align-items:baseline}.state{font-weight:650;white-space:nowrap}.up{color:var(--up)}.down{color:var(--down)}.unknown{color:var(--muted)}
button{font:inherit;font-weight:600;min-height:2.75rem;padding:.5rem 1rem;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}.act button{flex-shrink:0}
button.main{background:var(--accent);color:var(--on);border-color:var(--accent)}button:focus-visible{outline:3px solid var(--accent);outline-offset:2px}button:disabled{opacity:.5;cursor:not-allowed}
.act{display:flex;justify-content:space-between;align-items:center;gap:1rem}@media(max-width:34rem){.act{display:block}.act button{width:100%;margin-top:.6rem}}
dialog{max-width:28rem;border:1px solid var(--line);border-radius:14px;background:var(--card);color:var(--fg);padding:1.3rem}dialog::backdrop{background:rgba(0,0,0,.5)}textarea{width:100%;font:inherit;margin-top:.3rem;padding:.6rem;border:1px solid var(--muted);border-radius:10px;background:var(--bg);color:var(--fg)}textarea:focus-visible,a:focus-visible{outline:3px solid var(--accent);outline-offset:2px}a{color:var(--accent)}.links{display:flex;flex-wrap:wrap;gap:.3rem 1.4rem}.links a{display:inline-block;padding:.45rem 0}.answer{overflow-wrap:anywhere}.answer p{margin:.7rem 0}
.btns{display:flex;gap:.6rem;justify-content:flex-end;margin-top:1rem;flex-wrap:wrap}
`;

const JS = `
const d=document.querySelector("dialog"),m=document.querySelector("#msg");let act="";const n=document.querySelector("#note");
document.querySelectorAll("[data-act]").forEach(b=>b.addEventListener("click",()=>{act=b.dataset.act;d.querySelector("h2").textContent=b.dataset.name+"?";d.querySelector("p").textContent=b.dataset.about;n.hidden=act!=="diagnose";d.showModal()}));
d?.querySelector("[data-no]").addEventListener("click",()=>d.close());
d?.querySelector("[data-yes]").addEventListener("click",async e=>{e.target.disabled=true;let t="";try{const r=await fetch("/api/action",{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({action:act,note:act==="diagnose"?n.querySelector("textarea").value:undefined})});t=(await r.json()).message}catch{t="That didn't go through. Check your own internet connection and try again."}d.close();e.target.disabled=false;m.textContent=t;m.hidden=false;m.focus()});
document.querySelector("[data-panel]")?.addEventListener("click",async e=>{e.target.disabled=true;try{const r=await(await fetch("/api/panel",{method:"POST"})).json();if(r.url){m.textContent="Sign in and approve there, then come back here in two minutes: ";const a=document.createElement("a");a.href=r.url;a.target="_blank";a.rel="noopener noreferrer";a.textContent="open the sign-in page";m.append(a)}else m.textContent=r.message}catch{m.textContent="That didn't go through. Try again."}m.hidden=false;m.focus();hold=true});
let hold=false;
setInterval(()=>{if(!d?.open&&!hold&&!document.hidden)location.reload()},30000);
`;

export function render({ state, isAdmin, email, pending, blocked, log, now, nonce, contact, isDev = false, panelReady = true, panelName = "the hosting company", firm = "", answer = null, links = [] }) {
  const [title, text] = HEAD[state.overall];
  const button = (id, main) => {
    const a = ACTIONS[id];
    return `<button${main ? ' class="main"' : ""} data-act="${id}" data-name="${esc(a.name)}" data-about="${esc(a.about)}"${blocked[id] ? " disabled" : ""}>${esc(a.name)}</button>`;
  };
  const s = state.suggested;

  const reasons = new Set(RESTARTS.map((id) => blocked[id] ?? "")), same = reasons.size === 1 ? [...reasons][0] : "";
  const next = pending
    ? `<p><strong>${esc(ACTIONS[pending.action].name)}</strong> was asked for at ${time(pending.at)} and is running. This page updates by itself.</p>`
    : same && isAdmin ? `<p>${esc(same)}</p>`
    : s && isAdmin ? `<p><strong>Try this first.</strong> ${esc(ACTIONS[s].about)}</p><p>${button(s, true)}</p>`
    : s ? `<p>Ask an administrator to open this page and press <strong>${esc(ACTIONS[s].name)}</strong>.</p>` : "";
  const list = (outside) => state.services.filter((x) => Boolean(x.outside) === outside).map((x) => `<li><div class="row"><span>${esc(x.name)}</span><span class="state ${x.state}">${WORD[x.state]}</span></div>${x.state === "down" ? `<p class="muted">${esc(x.lost)}</p>` : ""}</li>`).join("");
  const actions = RESTARTS.map((id) => `<li class="act"><div><strong>${esc(ACTIONS[id].name)}</strong><p class="muted">${esc(blocked[id] && !same ? blocked[id] : ACTIONS[id].about)}</p></div>${button(id, false)}</li>`).join("");
  const history = log.length ? log.map((e) => `<li><div class="row"><span>${esc(e.text)}</span><span class="muted">${time(e.at)}</span></div></li>`).join("") : `<li class="muted">Nothing yet.</li>`;
  return `<!doctype html><html lang="en-GB"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>${esc(title)} | ${esc(`${firm} rescue`.trim())}</title><style nonce="${nonce}">${CSS}${MAP_CSS}</style></head><body><main>
<section class="card${state.overall !== "up" && state.overall !== "unsure" ? " bad" : ""}"><h1>${esc(title)}</h1>${text ? `<p>${esc(text)}</p>` : ""}${next}</section>
<p id="msg" class="card" tabindex="-1" role="status" hidden></p>
<p class="muted">Checked at ${time(now)}. ${state.lastBeat ? `The server last reported at ${time(state.lastBeat)}.` : "The server hasn't reported yet."}</p>
<h2>What's working</h2><div class="card">${drawMap(state)}</div>
<h2>In detail</h2><ul class="card">${list(false)}</ul>
<h2>Other companies' services</h2><p class="muted">These are checked for an answer only. Nothing on this page can restart them.</p><ul class="card">${list(true)}</ul>
${isAdmin ? `<h2>Fix something</h2><ul class="card">${actions}</ul>` : ""}
${isAdmin ? `<h2>Not sure what's wrong?</h2><div class="card"><div class="act"><div><strong>Ask the troubleshooter</strong><p class="muted">${esc(blocked.diagnose ?? "It reads the server's logs and the software, and tells you the cause and what to do.")}</p></div>${button("diagnose", false)}</div>${answer ? `<div class="answer"><p class="muted">Its last answer, ${time(answer.at)}. It's an AI, so check anything important.</p>${prose(answer.text)}</div>` : ""}</div>` : ""}
<h2>If that doesn't fix it</h2><div class="card"><p>Wait five minutes and look again: most restarts take that long to settle.</p><p>Restart the whole server only if the smaller buttons didn't work.</p>${contact ? `<p>Still down? Contact ${esc(contact)} and tell them what this page says.</p>` : ""}</div>
${links.length ? `<h2>The firm's sites</h2><p class="card links">${links.map(([name, url]) => `<a href="${esc(url)}">${esc(name)}</a>`).join("")}</p>` : ""}
<h2>What's happened</h2><ul class="card">${history}</ul>
${isDev ? `<h2>${esc(panelName)}</h2><div class="card act"><p>${panelReady ? "Connected: this page can restart the server even when it's frozen." : "Not connected, so this page can't restart a frozen server yet."}</p><button data-panel>${panelReady ? "Connect again" : `Connect ${esc(panelName)}`}</button></div>` : ""}
<p class="muted">Signed in as ${esc(email)}${isAdmin ? ", an administrator" : ""}.</p>
${isAdmin ? `<dialog><h2></h2><p></p><label id="note" hidden>What have you noticed? (optional)<textarea rows="3" maxlength="500" placeholder="For example: bundles stop half-way since this morning"></textarea><span class="muted">Please leave out clients' names.</span></label><div class="btns"><button data-no>Cancel</button><button class="main" data-yes>Yes, do it</button></div></dialog>` : ""}
</main><script nonce="${nonce}">${JS}</script></body></html>`;
}
