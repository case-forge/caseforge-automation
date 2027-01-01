
const store = new WeakMap();
const LIMIT = 200;
const MOST_STEPS_IN_A_STAGE = 60;

function historyOf(api, id) {
  if (!store.has(api)) store.set(api, new Map());
  const all = store.get(api);
  if (!all.has(id)) all.set(id, { past: [], future: [] });
  return all.get(id);
}
const cardOf = (api, id) => api.fns.caseflowBoard().cards.find((c) => c.id === id);
const finished = (card) => !card || Boolean(card.closedAs) || card.column === "concluded";
const copyOf = (api, email) => ({ done: api.fns.progressPercent(email).done, percent: percentDone(api, email, historyOf(api, email.referral.id)), column: cardOf(api, email.referral.id).column, referral: structuredClone(email.referral), workspace: structuredClone(email.workspace) });
function putBack(email, copy) {
  email.referral = structuredClone(copy.referral);
  email.workspace = structuredClone(copy.workspace);
}

export function recorded(api, action, moved, jumped = false) {
  const email = api.fns.activeEmail();
  if (!email) return action();
  const id = email.referral.id;
  const before = copyOf(api, email);
  const was = cardOf(api, id);
  const result = action();
  const now = cardOf(api, id);
  if (now && moved(result, was, now)) {
    const h = historyOf(api, id);

    h.past.push({ ...before, jumped, unlisted: Boolean(result) && result.kind === "human" });
    if (h.past.length > LIMIT) h.past.shift();
    h.future = [];
  }
  return result;
}

export const caseflowMoved = (event, was, now) => Boolean(event) && (event.kind === "auto" || (event.kind === "human" && !was.waiting && now.waiting));
const sendMoved = (_result, was, now) => was.waiting && (!now.waiting || now.step !== was.step);

export function sendWaiting(api) {
  return recorded(api, () => {
    const email = api.fns.activeEmail();
    if (api.fns.caseflowWaiting(email)) api.fns.caseflowNext(email);
    api.fns.sendClientDraft();
  }, sendMoved);
}

function shift(api, email, from, to) {
  const copy = from.pop();
  to.push({ ...copyOf(api, email), unlisted: copy.unlisted, jumped: copy.jumped });
  putBack(email, copy);
  return copy.unlisted ? 0 : 1;
}
function open(api, id) {
  if (!cardOf(api, id)) return null;
  api.state.activeEmailId = id;
  return api.fns.activeEmail();
}

function done(api, moved, listed = 0, events = []) {
  api.fns.render();
  return { moved, listed, events };
}

export function stepBack(api, id) {
  const email = open(api, id);
  const h = historyOf(api, id);
  if (!email || !h.past.length) return done(api, 0);
  return done(api, -1, -shift(api, email, h.past, h.future));
}

export function stepAgain(api, id) {
  const email = open(api, id);
  const h = historyOf(api, id);
  if (!email || !h.future.length) return done(api, 0);
  return done(api, 1, shift(api, email, h.future, h.past));
}

export function stageBack(api, id) {
  const email = open(api, id);
  const h = historyOf(api, id);
  if (!email) return done(api, 0);
  const here = cardOf(api, id).column;
  let moved = 0;
  let listed = 0;
  const back = () => { listed -= shift(api, email, h.past, h.future); moved -= 1; };
  while (h.past.length && cardOf(api, id).column === here) back();
  const target = cardOf(api, id).column;
  while (h.past.length && h.past[h.past.length - 1].column === target) back();
  return done(api, moved, listed);
}

export function stageForward(api, id) {
  const email = open(api, id);
  const h = historyOf(api, id);
  if (!email) return done(api, 0);
  const here = cardOf(api, id).column;
  const events = [];
  let moved = 0;
  let listed = 0;
  for (let i = 0; i < MOST_STEPS_IN_A_STAGE; i++) {
    const card = cardOf(api, id);
    if (card.column !== here || finished(card)) break;
    if (h.future.length) {
      listed += shift(api, email, h.future, h.past);
      moved += 1;
      continue;
    }
    const kept = h.past.length;
    if (card.waiting) {
      const subject = card.draft ? card.draft.subject : "the email";
      sendWaiting(api);
      if (h.past.length === kept) break;
      moved += 1;
      events.push({ step: card.step, label: `Sent: ${subject}.` });
      continue;
    }
    const event = recorded(api, () => api.fns.caseflowNext(email), caseflowMoved);
    if (h.past.length === kept) break;
    moved += 1;
    if (event.kind === "auto") events.push({ step: event.step, label: event.label });
  }
  return done(api, moved, listed, events);
}

const USUAL_STEPS = [1, 1, 1, 6, 3, 3, 6, 5, 16];
function percentDone(api, email, h) {
  const { done, total } = api.fns.progressPercent(email);
  if (done >= total) return 100;
  let towards = 0;
  while (towards < h.past.length && h.past[h.past.length - 1 - towards].done === done && !h.past[h.past.length - 1 - towards].jumped) towards += 1;
  const reached = Math.round(((done + Math.min(0.9, towards / USUAL_STEPS[done])) / total) * 100);

  const last = h.past[h.past.length - 1];
  return last && !last.jumped ? Math.max(reached, last.percent) : reached;
}

export function controls(api) {
  const out = {};
  for (const email of api.state.emails) {
    const id = email.referral.id;
    const h = historyOf(api, id);
    out[id] = { back: h.past.length, again: h.future.length, percent: percentDone(api, email, h), finished: finished(cardOf(api, id)) };
  }
  return out;
}
