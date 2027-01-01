
export const SILENT_AFTER_MS = 5 * 60_000;
export const ALERT_AFTER_MS = 5 * 60_000;
export const COMMAND_EXPIRES_MS = 5 * 60_000;
export const SERVER_RESTART_GAP_MS = 15 * 60_000;

export const SERVICES = [
  { id: "crm", name: "The CRM", lost: "Nobody can open client records or Case flow.", fix: "restart-crm" },
  { id: "database", name: "Client database", lost: "The CRM opens but has no clients in it.", fix: "restart-server" },
  { id: "connection", name: "Connection to the internet", lost: "The CRM, signing and the status board can't be reached from outside.", fix: "restart-connection" },
  { id: "signing", name: "Document signing", lost: "Clients can't open or sign documents.", fix: "restart-signing" },
  { id: "email", name: "New emails and referrals", lost: "New emails still arrive in Outlook, but the CRM doesn't pick them up.", fix: "restart-email" },
  { id: "board", name: "referrer's status board", lost: "referrer can't see how their referrals are going.", fix: "restart-board" },
  { id: "keys", name: "Key store (Microsoft)", lost: "Nothing can be restarted safely until this is back.", fix: null },
  { id: "microsoft", name: "Microsoft sign-in", lost: "Outlook, OneDrive and the key store can't be reached. Only Microsoft can fix it.", fix: null, outside: true },
  { id: "outlook", name: "Outlook and OneDrive", lost: "Emails and client folders can't be read or filed. Only Microsoft can fix it.", fix: null, outside: true },
  { id: "sending", name: "Automatic sending", lost: "Emails that normally send by themselves stay in Drafts.", fix: null, outside: true },
  { id: "ai", name: "AI drafting (OpenRouter)", lost: "Letters, statements and briefs can't be drafted automatically.", fix: null, outside: true },
  { id: "watcher", name: "The watcher (Azure)", lost: "Nothing is broken, but nobody would be told if this page itself stopped.", fix: null, outside: true },
  { id: "invites", name: "Signing emails (Resend)", lost: "Clients don't get signing emails, and nor do people who get alerts from this page.", fix: null, outside: true },
];

export const ACTIONS = {
  "restart-crm": { name: "Restart the CRM", about: "Takes about a minute. Anyone using it may need to refresh the page." },
  "restart-connection": { name: "Restart the connection", about: "Takes a few seconds. The CRM and signing drop out briefly." },
  "restart-signing": { name: "Restart signing", about: "Takes about a minute. No signed document is lost." },
  "restart-email": { name: "Restart email pick-up", about: "Takes a few seconds. No email is lost." },
  "restart-board": { name: "Restart the status board", about: "Takes a few seconds." },
  "restart-server": { name: "Restart the whole server", about: "Takes about five minutes, and everything stops while it happens." },
  diagnose: { name: "Find out what's wrong", about: "Takes about two minutes. It can restart one of the small things above if that's the cure, but never the whole server." },
};
export const RESTARTS = Object.keys(ACTIONS).filter((a) => a !== "diagnose");
export const ANSWER_KEPT_MS = 7 * 86_400_000;

export function assess(beat, now, outside = null) {
  const silent = !beat || now - beat.at > SILENT_AFTER_MS;
  const looked = outside && now - outside.at <= SILENT_AFTER_MS ? outside.services : {};
  const alive = silent && looked.front?.ok === true;
  const services = SERVICES.map((s) => {
    const seen = s.outside || (silent && s.id === "keys") ? looked[s.id] : silent ? (alive && s.id === "connection" ? { ok: true } : undefined) : beat.services?.[s.id];
    return { ...s, state: seen ? (seen.ok === true ? "up" : "down") : "unknown" };
  });
  const down = services.filter((s) => s.state === "down");
  const overall = alive ? "reports-stopped" : silent ? "server-down" : down.length ? "part-down" : services.some((s) => s.state === "unknown") ? "unsure" : "up";
  return { overall, silent, alive, services, down, lastBeat: beat?.at ?? null, suggested: alive ? null : suggest(silent, down) };
}

function suggest(silent, down) {
  if (silent) return "restart-server";
  if (down.some((s) => s.id === "keys")) return null;
  down = down.filter((s) => !s.outside);

  if (down.length > 2 || down.some((s) => s.id === "database")) return "restart-server";
  return down[0]?.fix ?? null;
}

export function refusal(action, { state, pending, lastServerRestart, now, isAdmin, panelReady = true }) {
  if (!isAdmin) return "Only an administrator can do this.";
  if (!Object.hasOwn(ACTIONS, action)) return "That isn't something this page can do.";
  if (action === "diagnose") {
    if (pending) return pending.action === action ? "It's already looking." : `"${ACTIONS[pending.action]?.name ?? "Another action"}" is still running. Wait for it to finish.`;
    if (state.silent) return "The server isn't reporting, so nothing on it can look.";
    return state.down.some((s) => s.id === "ai") ? "OpenRouter is down, and the troubleshooter needs it." : "";
  }
  if (state.down.some((s) => s.id === "keys")) return "The key store is down. Restarting now would leave services without their keys, so wait until it's back.";
  if (pending) return `"${ACTIONS[pending.action]?.name ?? "Another action"}" is still running. Wait for it to finish.`;
  if (lastServerRestart && now - lastServerRestart < SERVER_RESTART_GAP_MS) return "The server was restarted less than 15 minutes ago. Give it time to come back.";
  if (state.silent && action !== "restart-server") return "The server isn't answering, so only a full restart can reach it.";
  if (state.silent && !panelReady) return "The server isn't answering, and the link that could restart it from outside isn't set up.";
  return "";
}

export function alerts(state, memory, now) {
  const since = {}, told = new Set(memory?.told ?? []);

  const bad = [...(state.silent ? [{ id: state.alive ? "reports" : "server" }] : []), ...state.down.filter((s) => !state.silent || s.outside)];
  for (const s of bad) since[s.id] = memory?.since?.[s.id] ?? now;
  const fresh = bad.filter((s) => !told.has(s.id) && now - since[s.id] >= ALERT_AFTER_MS);
  fresh.forEach((s) => told.add(s.id));

  const known = new Set([...(state.silent ? [] : ["reports"]), ...(state.silent && !state.alive ? [] : ["server"]), ...state.services.filter((s) => s.state === "up").map((s) => s.id)]);
  const back = [...told].filter((id) => known.has(id));
  back.forEach((id) => told.delete(id));
  const nameOf = (id) => (id === "server" ? "The server" : id === "reports" ? "The server's reporting" : SERVICES.find((s) => s.id === id)?.name ?? id);
  return { down: fresh.map((s) => nameOf(s.id)), back: back.map(nameOf), memory: { since, told: [...told] } };
}
