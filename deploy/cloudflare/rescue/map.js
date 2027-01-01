
import { LINES, LOGOS } from "./icons.js";

const NODES = [
  ["crm", "CRM", 1, { line: "crm" }, ["database", "connection"]],
  ["database", "Client database", 1, { logo: "postgresql" }, []],
  ["email", "Email pick-up", 1, { line: "mail" }, ["outlook"]],
  ["board", "Status board", 1, { line: "board" }, ["connection"]],
  ["signing", "Signing", 1, { line: "sign" }, ["connection", "invites"]],
  ["connection", "Connection", 1, { logo: "cloudflare" }, []],
  ["ai", "OpenRouter", 2, { line: "route" }, []],
  ["sending", "Send gate", 2, { logo: "azurefunctions" }, ["microsoft"]],
  ["outlook", "Outlook, OneDrive", 2, { logo: "microsoftoutlook" }, ["microsoft"]],
  ["microsoft", "Microsoft sign-in", 2, { logo: "microsoft" }, []],
  ["keys", "Key store", 2, { logo: "microsoftazure" }, ["microsoft"]],
  ["invites", "Resend", 2, { logo: "resend" }, []],
];
const W = 720, H = 620, MID = [W / 2, H / 2 - 8];

export function layout() {
  const out = { server: MID };
  for (const ring of [1, 2]) {
    const of = NODES.filter((n) => n[2] === ring), rx = ring === 1 ? 165 : 295, ry = ring === 1 ? 145 : 252;
    of.forEach(([id], i) => { const a = ((i + (ring === 1 ? 0.5 : 0)) / of.length) * 2 * Math.PI - Math.PI / 2; out[id] = [Math.round(MID[0] + rx * Math.cos(a)), Math.round(MID[1] + ry * Math.sin(a))]; });
  }
  return out;
}

export function states(state) {
  const seen = Object.fromEntries(state.services.map((s) => [s.id, s.state])), needs = Object.fromEntries(NODES.map((n) => [n[0], n[4]]));
  const broken = (id, path = []) => seen[id] === "down" || (!path.includes(id) && needs[id].some((n) => broken(n, [...path, id])));
  return { server: state.alive ? "unknown" : state.silent ? "down" : "up", ...Object.fromEntries(NODES.map(([id]) => [id, seen[id] === "up" && broken(id) ? "hit" : seen[id] ?? "unknown"])) };
}

export const wires = () => NODES.flatMap(([id, , ring, , needs]) => [...(ring === 1 || ["ai", "keys", "sending"].includes(id) ? [["server", id]] : []), ...needs.filter(() => id !== "sending").map((n) => [n, id])]);

export const MAP_CSS = `.map{width:100%;height:auto;display:block}.map line{stroke:var(--muted);stroke-opacity:.45;stroke-width:1.5}.map line.cut{stroke:var(--down);stroke-opacity:1;stroke-width:2.5;stroke-dasharray:6 5}
.map circle{fill:var(--card);stroke-width:3;stroke:var(--up)}.map .down circle{stroke:var(--down);fill:var(--downbg)}.map .hit circle{stroke:var(--hit);stroke-dasharray:5 4}.map .unknown circle{stroke:var(--muted);stroke-dasharray:3 4}
.map path{fill:var(--fg)}.map path.l{fill:none;stroke:var(--fg);stroke-width:2;stroke-linecap:round;stroke-linejoin:round}.map .down path{fill:var(--down)}.map .down path.l{fill:none;stroke:var(--down)}
.map text{fill:var(--fg);font-size:15px;font-weight:600;text-anchor:middle;paint-order:stroke;stroke:var(--card);stroke-width:5px;stroke-linejoin:round}.map .down text{fill:var(--down)}.map .word{font-size:13px;font-weight:500}
.key{display:flex;flex-wrap:wrap;gap:.3rem 1.1rem;margin-top:.5rem;font-size:.93rem}.key b{display:inline-block;width:.8rem;height:.8rem;border-radius:50%;border:3px solid var(--up);margin-right:.4rem;vertical-align:-.05rem}.key .down b{border-color:var(--down);background:var(--downbg)}.key .hit b{border:3px dashed var(--hit)}.key .unknown b{border:3px dotted var(--muted)}.key span{color:var(--fg)}`;

const WORD = { up: "", down: "Down", hit: "Affected", unknown: "Not known" };

export function drawMap(state) {
  const at = layout(), now = states(state), all = [["server", "Server", 0, { logo: "host" }, []], ...NODES];
  const lines = wires().map(([from, to]) => `<line x1="${at[from][0]}" y1="${at[from][1]}" x2="${at[to][0]}" y2="${at[to][1]}"${now[from] === "down" || now[to] === "down" ? ' class="cut"' : ""}/>`).join("");
  const marks = all.map(([id, name, ring, icon]) => {
    const r = ring ? 27 : 40, k = ring ? 1.15 : 1.7, d = icon.logo ? LOGOS[icon.logo] : LINES[icon.line];
    return `<g class="${now[id]}" transform="translate(${at[id]})"><circle r="${r}"/><path${icon.line ? ' class="l"' : ""} d="${d}" transform="translate(${-12 * k},${-12 * k}) scale(${k})"/><text y="${r + 18}">${name}</text>${WORD[now[id]] ? `<text class="word" y="${r + 34}">${WORD[now[id]]}</text>` : ""}</g>`;
  }).join("");
  const wrong = all.filter(([id]) => now[id] === "down" || now[id] === "hit").map(([id, name]) => `${name}: ${WORD[now[id]].toLowerCase()}`).join(", ");
  return `<svg class="map" viewBox="0 0 ${W} ${H}" role="img" aria-label="Map of the system. ${wrong || (state.overall === "up" ? "Everything is working" : "Some parts are not known")}.">${lines}${marks}</svg><div class="key"><span><b></b>Working</span><span class="down"><b></b>Down</span><span class="hit"><b></b>Affected by something that's down</span><span class="unknown"><b></b>Not known</span></div>`;
}
