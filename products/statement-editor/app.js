"use strict";

const token = (location.pathname.match(/^\/s\/([A-Za-z0-9_-]{43})$/) || [])[1];
const live = Boolean(token);
const $ = id => document.getElementById(id);
const all = sel => [...document.querySelectorAll(sel)];

$("faq").before(Object.assign($("boxes-top").cloneNode(true), { id: "boxes-bottom" }));
const mk = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
let ended = false;
const ENDED_TEXT = "This link has ended, so this page can no longer send your changes. To sign, use the signing link in our email. Otherwise please contact us.";
let doc, texts, original, values, originalValues, open = new Set(), expanded = new Set(), amending = false, editing = false, applied = {}, loaDone = false, signStep = 0;

const seen = new Set();
function track(name, n) {
  if (!live) return;
  const key = name + ":" + n;
  if (seen.has(key)) return;
  seen.add(key);
  try { fetch(`/api/s/${token}/event`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(n === undefined ? { e: name } : { e: name, n }), keepalive: true }).catch(() => {}); } catch (e) {   }
}

const changed = i => texts[i] !== original[i];
const changes = () => doc.paras.map((p, i) => i).filter(changed);
const changedDetails = () => doc.details.filter(d => values[d.key] !== originalValues[d.key]);
const total = () => changes().length + changedDetails().length;
const questionFor = n => (doc.questions || []).find(q => q.para === n);

function chip(p, i, r) {
  const value = texts[i].slice(r.s, r.e);
  if (r.kind === "withheld") {
    const b = mk("button", "chip withheld", value); b.type = "button"; b.title = "Withheld because you asked for it";
    b.onclick = () => { $("addrnote").hidden = !$("addrnote").hidden; };
    return b;
  }
  if (!amending) { const s = mk("span", "chip", value); s.title = r.label; return s; }
  const b = mk("button", "chip", value); b.type = "button"; b.title = r.label + ": tap to change";
  b.onclick = () => {
    track("edit_chip", p.n);
    const inp = mk("input", "chipin"); inp.type = "text"; inp.value = value; inp.size = Math.max(6, value.length + 1);
    inp.setAttribute("aria-label", r.label);
    let done = false;
    const commit = keep => {
      if (done) return;
      done = true;
      if (keep && inp.value !== value) {
        const d = doc.details.find(x => applied[x.key] === value), where = d && reach(d.key, value);
        const here = where === true || (where && where.test(texts[i]));
        texts[i] = texts[i].slice(0, r.s) + inp.value + texts[i].slice(r.e);
        if (here && inp.value.trim()) { values[d.key] = inp.value; carry(); }
      }
      render();
    };
    inp.onblur = () => commit(true);
    inp.onkeydown = e => { if (e.key === "Enter") commit(true); if (e.key === "Escape") commit(false); };
    b.replaceWith(inp); inp.focus(); inp.select();
  };
  return b;
}

const spansFor = i => (doc.highlights && doc.highlights[String(i)] && !changed(i)) ? doc.highlights[String(i)] : detect(texts[i], doc);
const quiet = (p, i) => p.fixed && !p.lead && p.kind !== "heading" && !expanded.has(i) && !changed(i) && !questionFor(p.n) && spansFor(i).length === 0;

function paragraph(p, i) {
  const row = mk("div", "para");
  if (p.kind === "heading") { row.className = "para hd"; row.appendChild(mk("div", "num", "")); row.appendChild(mk("p", "hdt", texts[i])); return row; }
  if (quiet(p, i)) {
    row.className = "para fold"; row.appendChild(mk("div", "num", p.n + "."));
    const b = mk("button", "foldbtn"); b.type = "button";
    b.append(mk("span", "tag", "Standard wording"), document.createTextNode(" " + texts[i].split(/\s+/).slice(0, 9).join(" ") + " …  "), mk("span", "show", "Read it"));
    b.onclick = () => { expanded.add(i); render(); };
    row.appendChild(b); return row;
  }
  row.appendChild(mk("div", p.kind === "sub" ? "num sub" : "num", p.lead ? "" : p.kind === "sub" ? p.label : p.n + "."));
  const body = mk("div", "body" + (changed(i) ? " changed" : ""));
  if (open.has(i)) {
    const ta = mk("textarea"); ta.rows = Math.min(14, Math.max(4, Math.ceil(texts[i].length / 70)));
    ta.value = texts[i]; ta.setAttribute("aria-label", "Paragraph " + p.n);

    ta.addEventListener("input", () => { texts[i] = ta.value; refresh(); });
    const tools = mk("div", "tools");
    const done = mk("button", "btn", "Done"); done.type = "button"; done.onclick = () => { texts[i] = ta.value; open.delete(i); render(); };
    const undo = mk("button", "btn", "Put back the original"); undo.type = "button"; undo.onclick = () => { track("undo", p.n); texts[i] = original[i]; open.delete(i); render(); };
    tools.append(done, undo); body.append(ta, tools); setTimeout(() => ta.focus(), 0);
  } else if (!p.lead && isDeleted(texts[i])) {
    body.appendChild(mk("p", "gone", "This paragraph will be taken out."));
    const undo = mk("button", "btn", "Put it back"); undo.type = "button"; undo.onclick = () => { texts[i] = original[i]; render(); };
    body.appendChild(undo);
  } else {
    const t = mk("p"); let at = 0;
    spansFor(i).forEach(r => { t.appendChild(document.createTextNode(texts[i].slice(at, r.s))); t.appendChild(chip(p, i, r)); at = r.e; });
    t.appendChild(document.createTextNode(texts[i].slice(at))); body.appendChild(t);
    if (amending && p.edit !== "locked") {
      const tools = mk("div", "tools");
      const edit = mk("button", "btn", "Edit paragraph"); edit.type = "button"; edit.onclick = () => { track("edit_para", p.n); open.add(i); render(); };
      tools.appendChild(edit);
      if (changed(i)) tools.appendChild(mk("span", "tag yes", "Changed"));
      body.appendChild(tools);
    }
  }
  const q = p.n > 0 ? questionFor(p.n) : null;
  if (q) {
    const card = mk("div", "qcard");
    card.appendChild(mk("span", "tag q", "A question from us about this paragraph"));
    card.appendChild(mk("p", "", q.text));

    card.appendChild(mk("p", "qhint", amending ? "Change the paragraph above so that it says what is right." : "Press Amend, then change the paragraph so that it says what is right."));
    body.appendChild(card);
  }
  row.appendChild(body); return row;
}

const POSTCODE = /^[A-Z]{1,2}\d[A-Z\d]? ?\d[A-Z]{2}$/i;
function addressParts(text) {
  const bits = String(text || "").split(",").map(x => x.trim()).filter(Boolean);
  const code = bits.length && POSTCODE.test(bits[bits.length - 1]) ? bits.pop() : "";
  return [bits[0] || "", bits[1] || "", bits[2] || "", bits.slice(3).join(", "), code];
}
const joinAddress = parts => parts.map(x => x.trim()).filter(Boolean).join(", ");
function addressBoxes(key, label) {
  const host = mk("div", "addr"), parts = addressParts(values[key]);
  ["Line 1", "Line 2", "Line 3", "Line 4", "Postcode"].forEach((name, i) => {
    const inp = mk("input"); inp.type = "text"; inp.value = parts[i]; inp.placeholder = name; inp.setAttribute("aria-label", label + ", " + name);
    inp.addEventListener("input", () => {
      track("edit_detail"); parts[i] = inp.value;
      const joined = joinAddress(parts);
      values[key] = joined === joinAddress(addressParts(originalValues[key])) ? originalValues[key] : joined;
      refresh();
    });
    inp.addEventListener("change", carry);
    host.appendChild(inp);
  });
  return host;
}

const escapeRe = x => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const wholeWords = x => new RegExp("(?<![\\p{L}\\p{N}])" + escapeRe(x) + "(?![\\p{L}\\p{N}])", "gu");
const FULL_DATE = /^(\d{1,2}[./]\d{1,2}[./]\d{2,4}|\d{1,2}(st|nd|rd|th)? (of )?\p{L}+ \d{4})$/u;
const ABOUT = { rel: /relationship|\bIR\b/i, mar: /marri|civil partnership/i };

function reach(key, was) {
  const old = String(was).trim();
  if (old.length < 3 || /^(not married|not applicable|none|n\/a)$/i.test(old)) return false;
  if (doc.details.some(d => d.key !== key && applied[d.key] === was)) return /_dob$/.test(key) ? ownDate(key, was) : false;
  if (key === "latest" && !FULL_DATE.test(String(values[key]).trim())) return false;
  if (/(_name|_dob|addr)$/.test(key) || FULL_DATE.test(old)) return true;
  return ABOUT[key.slice(0, 3)] && /\d{4}/.test(old) ? ABOUT[key.slice(0, 3)] : false;
}

const nameOf = key => String(applied[key.replace(/_dob$/, "_name")] || "").trim();
const sharers = (key, date) => doc.details.filter(d => d.key !== key && /_dob$/.test(d.key) && applied[d.key] === date);
function ownDate(key, date) {
  const mine = nameOf(key), others = sharers(key, date).map(d => nameOf(d.key)).filter(Boolean);
  return mine ? { mine, others } : false;
}
function swapOwn(text, from, to, who) {
  let since = 0;
  return text.replace(/\d{1,2}[./]\d{1,2}[./]\d{2,4}/g, (date, at) => {
    const before = text.slice(since, at); since = at + date.length;
    return date === from && wholeWords(who.mine).test(before) && !who.others.some(n => wholeWords(n).test(before)) ? to : date;
  });
}
const swapIn = (text, from, to, where) => where.mine ? swapOwn(text, from, to, where) : where === true ? text.replace(wholeWords(from), () => to)
  : text.replace(/[^.!?]+[.!?]*/g, sentence => where.test(sentence) ? sentence.replace(wholeWords(from), () => to) : sentence);

const twinAsk = mk("div", "twinask"); twinAsk.hidden = true;
$("dates").closest("table").before(twinAsk);
function askTwins(others, was, now) {
  const who = others.map(d => nameOf(d.key) || d.label);
  const yes = mk("button", "btn", "Yes, change it too"), no = mk("button", "btn", "No");
  yes.type = no.type = "button";
  yes.onclick = () => {
    others.forEach(d => { values[d.key] = now; applied[d.key] = now; });

    if (!doc.details.some(d => /_dob$/.test(d.key) && applied[d.key] === was)) doc.paras.forEach((p, i) => { if (p.edit !== "locked") texts[i] = texts[i].replace(wholeWords(was), () => now); });
    twinAsk.hidden = true; render();
  };
  no.onclick = () => { twinAsk.hidden = true; };
  twinAsk.textContent = ""; twinAsk.append(mk("p", "", "Change the date of birth for " + who.join(" and ") + " too? It was also " + was + "."), yes, no);
  twinAsk.hidden = false;
}
function carry() {
  let moved = false;
  doc.details.forEach(d => {
    const was = applied[d.key], now = values[d.key];
    const where = was !== now && String(now).trim() && !/^(ongoing|not married|not applicable)$/i.test(now) ? reach(d.key, was) : false;
    if (!where) return;
    const swaps = [[was, now]];
    if (/_name$/.test(d.key)) {
      const a = was.split(/\s+/), b = now.trim().split(/\s+/);
      if (a.length === b.length) a.forEach((word, i) => { if (word !== b[i] && word.length >= 3) swaps.push([word, b[i]]); });
      doc.names = (doc.names || []).map(x => x === was ? now : x);
    }
    doc.paras.forEach((p, i) => { if (p.edit !== "locked") swaps.forEach(([from, to]) => { texts[i] = swapIn(texts[i], from, to, where); }); });
    const twins = where.mine ? sharers(d.key, was) : [];
    applied[d.key] = now; moved = true;
    if (twins.length) askTwins(twins, was, now);
  });
  if (moved) drawParas();
}

function setDetail(key, value) { track("edit_detail"); values[key] = value; refresh(); }

function nameBoxes(key, label) {
  const host = mk("div", "addr"), words = String(values[key] || "").trim().split(/\s+/).filter(Boolean);
  const parts = [words.length > 1 ? words.slice(0, -1).join(" ") : words[0] || "", words.length > 1 ? words[words.length - 1] : ""];
  ["First name", "Last name"].forEach((name, i) => {
    const inp = mk("input"); inp.type = "text"; inp.value = parts[i]; inp.placeholder = name; inp.setAttribute("aria-label", label + ", " + name);
    inp.addEventListener("input", () => { parts[i] = inp.value; const joined = joinName(parts); setDetail(key, joined === joinName([originalValues[key]]) ? originalValues[key] : joined); });
    inp.addEventListener("change", carry);
    host.appendChild(inp);
  });
  return host;
}
const joinName = parts => parts.join(" ").trim().replace(/\s+/g, " ");

function isoDate(text) {
  const m = String(text || "").trim().match(/^(\d{1,2})[./](\d{1,2})[./](\d{2}|\d{4})$/);
  if (!m) return "";
  const year = m[3].length === 4 ? Number(m[3]) : Number(m[3]) + (Number(m[3]) > new Date().getFullYear() % 100 ? 1900 : 2000);
  return year + "-" + m[2].padStart(2, "0") + "-" + m[1].padStart(2, "0");
}
function writtenDate(iso, like) {
  const [y, m, d] = iso.split("-");
  return [d, m, /[./]\d{4}$/.test(like) ? y : y.slice(2)].join(/\//.test(like) ? "/" : ".");
}
function dateBox(key, label) {
  const inp = mk("input"); inp.type = "date"; inp.min = "1900-01-01"; inp.max = new Date().toISOString().slice(0, 10);
  inp.value = isoDate(values[key]); inp.setAttribute("aria-label", label);
  inp.addEventListener("input", () => {
    if (!inp.value || inp.value < inp.min || inp.value > inp.max) return;
    setDetail(key, inp.value === isoDate(originalValues[key]) ? originalValues[key] : writtenDate(inp.value, originalValues[key]));
  });
  inp.addEventListener("blur", carry);
  return inp;
}

const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const NO_DATE = { rel_end: ["Ongoing"], mar_start: ["Not married"], mar_end: ["Ongoing", "Not applicable"] };
function dateParts(text) {
  const v = String(text || "").trim();
  let m = v.match(/^(\d{1,2})[./](\d{1,2})[./](\d{4})$/);
  if (m) return [String(Number(m[1])), MONTH_NAMES[Number(m[2]) - 1] || "", m[3]];
  m = v.match(/^(?:(?:(\d{1,2})(?:st|nd|rd|th)? (?:of )?)?([A-Z][a-z]+) )?((?:19|20)\d{2})$/);
  return m && (!m[2] || MONTH_NAMES.includes(m[2])) ? [m[1] ? String(Number(m[1])) : "", m[2] || "", m[3]] : null;
}
function partBoxes(key, label) {
  const host = mk("div", "dparts"), now = String(values[key] || "").trim(), parts = dateParts(now) || ["", "", ""];
  const list = (name, blank, options, chosen) => {
    const s = mk("select"); s.setAttribute("aria-label", label + ", " + name);
    [["", blank], ...options.map(o => [o, o])].forEach(([value, text]) => { const o = mk("option", "", text); o.value = value; s.appendChild(o); });
    s.value = chosen; host.appendChild(s); return s;
  };
  const thisYear = new Date().getFullYear(), years = Array.from({ length: thisYear - 1939 }, (_, i) => String(thisYear - i));
  const asWritten = now && !dateParts(now) && !(NO_DATE[key] || []).includes(now) ? [now] : [];
  const day = list("day", "Day", [], ""), month = list("month", "Month", MONTH_NAMES, parts[1]);
  const year = list("year", "Year", [...asWritten, ...(NO_DATE[key] || []), ...years], parts[2] || (now && !dateParts(now) ? now : ""));
  const fill = chosen => {
    const days = month.value ? new Date(Number(year.value) || 2000, MONTH_NAMES.indexOf(month.value) + 1, 0).getDate() : 0;
    day.textContent = "";
    ["", ...Array.from({ length: days }, (_, i) => String(i + 1))].forEach(v => { const o = mk("option", "", v || "Day"); o.value = v; day.appendChild(o); });
    day.value = Number(chosen) <= days ? chosen : ""; day.disabled = !days;
  };
  fill(parts[0]);
  const take = () => {
    const dated = /^\d{4}$/.test(year.value);
    month.disabled = Boolean(year.value) && !dated;
    if (month.disabled) month.value = "";
    fill(day.value);
    if (!year.value) return;
    const written = dated ? [day.value, month.value, year.value].filter(Boolean).join(" ") : year.value;
    const was = dateParts(originalValues[key]);
    setDetail(key, was && dated && was.join("|") === [day.value, month.value, year.value].join("|") ? originalValues[key] : written);
    carry();
  };
  [day, month, year].forEach(s => s.addEventListener("change", take));
  month.disabled = Boolean(year.value) && !/^\d{4}$/.test(year.value);
  return host;
}

function valueCell(key, label, caption) {
  const td = mk("td"); if (caption) td.dataset.l = caption;
  if (!amending && !editing) { td.textContent = values[key]; return td; }
  if (/addr/.test(key)) { td.appendChild(addressBoxes(key, label)); return td; }
  if (/_name$/.test(key)) { td.appendChild(nameBoxes(key, label)); return td; }
  if (/_dob$/.test(key)) { td.appendChild(dateBox(key, label)); return td; }
  if (/^(rel_|mar_|latest$)/.test(key)) { td.appendChild(partBoxes(key, label)); return td; }
  const inp = mk("input"); inp.type = "text"; inp.value = values[key]; inp.setAttribute("aria-label", label);
  inp.classList.toggle("edited", values[key] !== originalValues[key]);
  inp.addEventListener("input", () => { track("edit_detail"); values[key] = inp.value; inp.classList.toggle("edited", values[key] !== originalValues[key]); refresh(); });
  inp.addEventListener("change", carry);
  td.appendChild(inp); return td;
}
function drawDetails() {
  const people = $("people"); people.textContent = "";
  doc.people.forEach(p => {
    const tr = mk("tr"); tr.appendChild(mk("th", "", p.role)); tr.firstChild.scope = "row";
    tr.appendChild(valueCell(p.key + "_name", (p.who || p.role) + " name", "Name")); tr.appendChild(valueCell(p.key + "_dob", (p.who || p.role) + " date of birth", "Date of birth"));
    people.appendChild(tr);
  });
  const dates = $("dates"); dates.textContent = "";

  const married = !/^(|not married|n\/a|none|-)$/i.test((originalValues.mar_start || "").trim());
  [["Relationship", "rel_start", "rel_end"], ["Marriage", "mar_start", "mar_end"], ["Latest incident", "latest", ""]].forEach(([role, a, b]) => {
    if (a === "mar_start" && !married && !amending) return;
    const tr = mk("tr"); tr.appendChild(mk("th", "", role)); tr.firstChild.scope = "row";

    tr.appendChild(b ? valueCell(a, role + " start date", "Start date") : mk("td"));
    tr.appendChild(valueCell(b || a, role + (b ? " end date" : " date"), b ? "End date" : "Date")); dates.appendChild(tr);
  });
  const host = $("details"); host.textContent = "";
  doc.facts.filter(d => !/^(rel|mar)_/.test(d.key) && d.key !== "latest").forEach(d => {
    const tr = mk("tr"); tr.appendChild(mk("th", "", d.label)); tr.firstChild.scope = "row";
    tr.appendChild(valueCell(d.key, d.label)); host.appendChild(tr);
  });
  $("dmode").textContent = editing ? "Done" : "Edit"; $("dmode").hidden = amending;
}

const setText = (sel, text) => all(sel).forEach(e => { e.textContent = text; });
function refresh() {
  const n = total();
  $("count").textContent = !amending ? "Read only" : n ? `${n} change${n > 1 ? "s" : ""}` : "Nothing changed yet";
  $("howto").hidden = !amending;
  const lockAmend = !amending && (!loaDone || signStep === 2 || ended);
  all(".b-amend").forEach(b => { b.setAttribute("aria-pressed", String(amending)); b.classList.toggle("locked", lockAmend); b.setAttribute("aria-disabled", String(lockAmend)); });
  setText(".t-amend", amending ? "Finish editing" : "Amend statement");
  setText(".s-amend", amending ? "Sends your changes to us." : "Change what is wrong.");
  all(".b-sign").forEach(b => { const off = !loaDone || amending || total() > 0; b.classList.toggle("locked", off); b.setAttribute("aria-disabled", String(off)); });
  setText(".t-sign", signStep === 2 ? "Sign statement \u2713" : "Sign statement");
  setText(".s-sign", amending || (doc && total() > 0) ? "Off: you have changes. We email you a new statement to sign." : signStep === 2 ? "Click to open it again." : "Opens in a new tab.");
  setText(".t-loa", loaDone ? "Letter of authority \u2713" : "Sign letter of authority");
  setText(".s-loa", doc && doc.loa_signed ? "Already signed. Thank you." : loaDone ? "Click to open it again." : "Opens in a new tab.");
}
function render() {
  drawParas(); drawDetails(); refresh();
}
function drawParas() {
  const host = $("paras"); host.textContent = "";
  doc.paras.forEach((p, i) => host.appendChild(paragraph(p, i)));
  refresh();
}

function info(text, box) { all(".infobox").forEach(e => { const mine = e.parentElement === (box || $("boxes-top")); e.hidden = !text || !mine; e.textContent = mine ? text || "" : ""; }); }

function openTab(url, box, said) {
  const w = window.open(url, "_blank");
  if (w) { try { w.opener = null; } catch (e) {   } }
  info(said, box);
  if (w) return w;
  track("err_popup_blocked");
  const target = box || $("boxes-top"), line = target.querySelector(".infobox");
  const a = mk("a", "", "Open it here"); a.href = url; a.target = "_blank"; a.rel = "noopener";
  line.hidden = false; line.append(document.createTextNode(" Your browser stopped it opening. "), a, document.createTextNode("."));
}

const NEED_LOA = { title: "Sign your letter of authority first", text: "This is your permission for us to act for you: to speak to the court and others about your case, and to see the information we need. We cannot go further without it, so your statement cannot be signed or changed until you have opened it. Press the blue button to sign it." };
function needLoa(box) { info("", box); guide = { i: 0, solo: (box || $("boxes-top")).querySelector(".b-loa") }; guideShow(0); }

const tabModal = mk("dialog", "modal"); document.body.append(tabModal);
function showModal(title, text, link, choices) {
  const box = mk("div", "modal-in"), row = mk("div", "modal-row");
  (choices || [["OK"]]).forEach(([words, act]) => { const b = mk("button", "btn", words); b.type = "button"; b.onclick = () => { tabModal.close(); if (act) act(); }; row.append(b); });
  box.append(mk("b", "", title), mk("p", "", text));
  if (link) { const a = mk("a", "", link.words); a.href = link.url; a.target = "_blank"; a.rel = "noopener"; box.append(a); }
  box.append(row); tabModal.textContent = ""; tabModal.append(box);
  if (!tabModal.open) tabModal.showModal();
}
function openedModal(what, opened, url) {
  if (opened) return showModal("Opened in a new tab", "Your " + what + " has opened in a new tab. If you go there and sign it, come back to this page to carry on.");
  showModal("Your browser stopped it opening", "Press the link below to open your " + what + ", then come back to this page to carry on.", { url, words: "Open the " + what });
}
tabModal.addEventListener("click", e => { if (e.target === tabModal) tabModal.close(); });
tabModal.addEventListener("close", () => { if (guide) guideShow(guide.i); });
all(".b-loa").forEach(b => b.onclick = () => {
  if (doc && doc.loa_signed) return info("Your letter of authority is already signed. Thank you.", b.closest(".boxes"));
  track("loa");
  loaDone = true; refresh();
  if (live && doc.loa_url) return openedModal("letter of authority", Boolean(openTab(doc.loa_url, b.closest(".boxes"), "Your letter of authority has opened in a new tab. We cannot see whether you signed it there, so if you have already signed, nothing more is needed.")), doc.loa_url);
  info("In the real page this opens your letter of authority in Documenso in a new tab. Once you have opened it, the other two buttons switch on. We cannot see whether you signed it there, so if you have already signed, nothing more is needed.", b.closest(".boxes"));
  openedModal("letter of authority", true);
});

function openToSign(box) {
  signStep = 2; track("sign_open"); refresh();
  if (live && doc.sign_url) return openedModal("witness statement", Boolean(openTab(doc.sign_url, box, "Your statement has opened in a new tab to sign. Amending is now switched off, so the old statement cannot be signed and amended at once.")), doc.sign_url);
  info("In the real page this opens your witness statement in Documenso to sign. This prototype opens nothing.", box); openedModal("witness statement", true);
}
all(".b-sign").forEach(b => b.onclick = () => {
  const box = b.closest(".boxes");
  if (amending) { track("err_sign_while_amending"); return info("You are amending, so signing is switched off. Press \"Finish editing\" first.", box); }
  if (total() > 0) { track("err_sign_while_amending"); return info("You have changed something, so this statement can no longer be signed. Send your changes: we then email you the new statement to sign.", box); }
  if (!loaDone) { track("err_sign_needs_loa"); return needLoa(box); }
  track("sign");
  if (signStep === 2) {
    if (live && doc.sign_url) return openedModal("witness statement", Boolean(openTab(doc.sign_url, box, "Your statement has opened in a new tab again.")), doc.sign_url);
    return info("Your statement is with Documenso. If you need to change something after all, please contact us.", box);
  }
  showModal("Are you sure?", "Once you sign the statement now, you can no longer amend it. Only sign it if you agree with it.", null, [["Go back"], ["I understand", () => openToSign(box)]]);
});
function startAmending() { signStep = 0; editing = false; amending = true; track("amend"); info(""); render(); $("paras").scrollIntoView({ block: "start" }); }

function finishEditing(box) {
  carry();
  if (open.size) return showModal("You have unsaved edits", "Press \"Done\" or \"Put back the original\" on each open paragraph before you finish.", null, [["Go back", () => { const ta = $("paras").querySelector("textarea"); if (ta) ta.scrollIntoView({ block: "center", behavior: "smooth" }); }]]);
  if (total() === 0) {
    if (doc.amend_only || (live && !doc.sign_url)) return showModal("No changes were made", "Would you like to send your statement back as it is?", null, [["Continue editing"], ["Send as it is", () => { track("finish"); submit(); }]]);
    if (editOnly) return showModal("No changes were made", "You have not changed anything. To sign your statement as it is, press the green Approve button in your email.", null, [["Continue editing"]]);
    return showModal("No changes were made", "Would you like to sign your statement as it is?", null, [["Continue editing"], ["Sign statement", () => { track("finish"); amending = false; info(""); render(); track("sign"); openToSign(box); }]]);
  }
  showModal("Send your changes?", "We will email you your amended statement to sign. Do not sign the old one. You cannot use this link again.", null, [["Go back"], ["I understand", () => { track("finish"); submit(); }]]);
}
all(".b-amend").forEach(b => b.onclick = () => {
  const box = b.closest(".boxes");
  if (amending) return finishEditing(box);
  if (!loaDone) { track("err_amend_needs_loa"); return needLoa(box); }
  if (ended) { track("err_link_ended"); return info(ENDED_TEXT, box); }
  if (signStep === 2) { track("err_amend_after_sign"); return info("You have started signing, so the statement cannot be amended here. Please contact us if something is wrong.", box); }
  showModal("Are you sure?", "If you change the statement and send it, the current signing link is cancelled. We will email you your amended statement to sign.", null, [["Go back"], ["I understand", startAmending]]);
});

$("dmode").onclick = () => {
  const box = $("boxes-top");
  if (editing) {
    carry(); editing = false;
    if (total() > 0) { amending = true; signStep = 0; track("amend"); info("Your changes are in the statement. Press \"Finish editing\" to send them.", box); showModal("Send your changes", "Press \"Finish editing\" to send them. We will then email you a new statement to sign. Do not sign the old one."); }
    return render();
  }
  if (!loaDone) { track("err_amend_needs_loa"); return needLoa(box); }
  if (ended) { track("err_link_ended"); return info(ENDED_TEXT, box); }
  if (signStep === 2) { track("err_amend_after_sign"); box.scrollIntoView({ block: "center", behavior: "smooth" }); return info("You have started signing, so the statement cannot be changed here. Please contact us if something is wrong.", box); }
  signStep = 0; editing = true; info(""); render();
};
const payloadOf = () => ({
  details: changedDetails().map(d => ({ key: d.key, after: values[d.key] })),
  paragraphs: changes().map(i => ({ i, after: isDeleted(texts[i]) ? null : texts[i] })),
});
let sending = false;
let editOnly = false;
function refusedPage() {
  clearInterval(clockTimer); $("clock").hidden = true;
  $("edit").hidden = true; $("details-sec").hidden = true; all(".boxes").forEach(b => { b.hidden = true; }); $("faq").hidden = true; $("done").hidden = false;
  $("done").querySelector("h2").textContent = "This link is no longer available";
  $("donetext").textContent = "Please contact us if you need to make a change to your statement.";
  bugsButton.hidden = true;
  $("changelist").textContent = ""; $("payload-box").hidden = true; $("waiting").hidden = true; $("lastround").hidden = true; clearTimeout(pollTimer); window.scrollTo(0, 0);
}
function submit() {
  carry();
  if (!live) return showDone();
  if (ended) { track("err_link_ended"); return info(ENDED_TEXT); }
  if (sending) return;
  sending = true;
  fetch(`/api/s/${token}/submit`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payloadOf()) })
    .then(r => {
      if (r.status === 404) { track("err_link_refused"); return refusedPage(); }
      if (!r.ok) throw new Error("not sent");
      showDone();
    })
    .catch(() => { track("err_not_sent"); info("Your changes were not sent. Nothing has been lost: please press the button again, or contact us."); })
    .finally(() => { sending = false; });
}
function showDone() {
  open.clear();
  const n = total();
  $("edit").hidden = true; $("details-sec").hidden = true; all(".boxes").forEach(b => { b.hidden = true; }); $("done").hidden = false; info("");
  $("done").querySelector("h2").textContent = n ? "Amendments sent" : "Thank you";
  $("donetext").textContent = n
    ? `In the real page your ${n} change${n > 1 ? "s" : ""} would now go to us and we would make them. `
    : "You did not change anything, so we would keep your statement exactly as it is. ";
  $("donetext").textContent += "The same page then shows your new statement, ready to read and sign. This prototype sent nothing.";
  $("payload-box").hidden = live;
  $("payload").textContent = JSON.stringify({
    details: changedDetails().map(d => ({ field: d.label, before: originalValues[d.key], after: values[d.key] })),
    paragraphs: changes().map(i => ({ para: doc.paras[i].n, before: original[i], after: isDeleted(texts[i]) ? null : texts[i] })),
  }, null, 2);
  const list = $("changelist"); list.textContent = "";
  changedDetails().forEach(d => {
    const c = mk("div", "change"); c.appendChild(mk("span", "tag", d.label));
    const p = mk("p"); p.append(mk("del", "", originalValues[d.key]), document.createTextNode("  →  "), mk("ins", "", values[d.key])); c.appendChild(p); list.appendChild(c);
  });
  changes().forEach(i => {
    const c = mk("div", "change"); c.appendChild(mk("span", "tag", "Paragraph " + doc.paras[i].n + (isDeleted(texts[i]) ? " · to be taken out" : "")));
    const p = mk("p");
    diffWords(original[i], isDeleted(texts[i]) ? "" : texts[i]).forEach(r => p.appendChild(r.t === "same" ? document.createTextNode(r.s) : mk(r.t, "", r.s)));
    c.appendChild(p); list.appendChild(c);
  });
  if (live) waiting({}, true);
  window.scrollTo(0, 0);
}

let pollTimer = 0;
function waiting(d, justSent) {
  clearInterval(clockTimer); $("clock").hidden = true; $("round").hidden = true; $("lastround").hidden = true;
  $("edit").hidden = true; $("details-sec").hidden = true; all(".boxes").forEach(b => { b.hidden = true; }); $("faq").hidden = true; $("done").hidden = false; info("");
  $("done").querySelector("h2").textContent = "Thank you, your changes have been sent";
  $("donetext").textContent = "We are preparing your amended statement and will email it to you to approve. Please do not sign any older copy. You can close this page.";
  if (!justSent) { $("changelist").textContent = ""; }

  $("payload-box").hidden = true; $("waiting").hidden = true; $("ready").hidden = true;
}

const canAlert = () => typeof Notification !== "undefined" && Notification.permission !== "denied";
function setAlert() {
  const on = typeof Notification !== "undefined" && Notification.permission === "granted";
  $("alert-btn").hidden = on || !canAlert();
  $("alert-text").textContent = on ? "Thank you. This page will alert you when it is ready, as long as you keep it open." : "";
}
$("alert-btn").addEventListener("click", () => {
  Promise.resolve(Notification.requestPermission()).then(setAlert).catch(setAlert);
});
function alertReady() {
  if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
  try { const n = new Notification("Your amended statement is ready", { body: "Open this page to read it and sign." }); n.onclick = () => { window.focus(); n.close(); }; } catch (e) {   }
}
$("ready-btn").addEventListener("click", () => { location.reload(); });
function poll() {
  clearTimeout(pollTimer);
  if (!live) return;
  pollTimer = setTimeout(() => {
    fetch(`/api/s/${token}/status`, { cache: "no-store" })
      .then(r => { if (r.status === 404) { refusedPage(); return null; } return r.json(); })
      .then(st => {
        if (!st) return;
        if (st.phase === "editing") { $("ready").hidden = false; $("waiting").hidden = true; $("done").querySelector("h2").textContent = "Your amended statement is ready"; $("donetext").textContent = "Please read it carefully. You can amend it again, or sign it."; document.title = "Ready: your amended statement"; alertReady(); return; }
        poll();
      })
      .catch(poll);
  }, 20000);
}

function drawLastRound(d) {
  const list = $("lastlist"); list.textContent = "";
  $("lastround-title").textContent = "What you changed last time" + (d.round > 1 ? ` (round ${d.round - 1})` : "");
  d.last_changes.forEach(c => {
    const box = mk("div", "change"); box.appendChild(mk("span", "tag", "Paragraph " + c.n + (c.after === null ? " · taken out" : "")));
    const p = mk("p");
    diffWords(c.before, c.after === null ? "" : c.after).forEach(r => p.appendChild(r.t === "same" ? document.createTextNode(r.s) : mk(r.t, "", r.s)));
    box.appendChild(p); list.appendChild(box);
  });
  $("lastround").hidden = false;
}

const ENDS = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", weekday: "long", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit", hour12: false });
let clockTimer = 0, warned = false;

function gone() {
  fetch(`/api/s/${token}/statement`, { cache: "no-store" }).then(r => { if (r.status === 404) refusedPage(); else setTimeout(gone, 3000); }).catch(() => setTimeout(gone, 5000));
}
function finish() { if (!ended) { ended = true; refresh(); info(ENDED_TEXT); gone(); } }

function gone() {
  fetch(`/api/s/${token}/statement`, { cache: "no-store" }).then(r => { if (r.status === 404) refusedPage(); else setTimeout(gone, 3000); }).catch(() => setTimeout(gone, 5000));
}
function startClock(d) {
  const ends = Date.parse(d.expires_at || ""), serverNow = Date.parse(d.now || "");
  if (!live || !isFinite(ends) || !isFinite(serverNow)) return;
  const offset = serverNow - Date.now();
  const pad = n => String(n).padStart(2, "0");
  $("clock-ends").textContent = "This link ends on " + ENDS.format(ends) + ".";
  $("clock").hidden = false;
  const tick = () => {
    const left = Math.max(0, Math.floor((ends - (Date.now() + offset)) / 1000));
    const hh = Math.floor(left / 3600), mm = Math.floor(left % 3600 / 60), ss = left % 60;
    $("clock-left").textContent = left === 0 ? "Time is up" : hh + ":" + pad(mm) + ":" + pad(ss);
    $("clock").classList.toggle("urgent", left < 86400);
    if (left > 0 && left <= 600 && amending && (total() > 0 || open.size > 0) && !warned) { warned = true; info("Less than 10 minutes left. Press \"Finish editing\" to send your changes before the time runs out."); }
    if (left === 0) { clearInterval(clockTimer); finish(); }
  };
  tick(); clockTimer = setInterval(tick, 1000);
}

const params = new URLSearchParams(location.search);
const dataName = /^[a-z0-9-]{1,40}$/.test(params.get("data") || "") ? params.get("data") : "statement";
let builtWith = "";
if (live) $("demo-banner").hidden = true;
const loading = live
  ? fetch(`/api/s/${token}/statement`).then(r => { if (!r.ok) throw new Error("gone"); builtWith = r.headers.get("X-Build-Id") || ""; return r.json(); })
  : fetch("demo/" + dataName + ".json").then(r => r.json());
loading.then(d => {
  const q = new URLSearchParams(location.search);
  if (live && d.phase === "received") return waiting(d, false);
  if (!live && q.get("state") === "waiting") { doc = d; return waiting({}, false); }
  if (q.get("address") === "given") {
    d.addressWithheld = false;
    d.paras[0].text = "I, Alex Example, of 1 Example Street, Sampletown, AB1 2CD, do say as follows:";
  }
  if (q.get("address") === "given") d.facts.unshift({ key: "addr", label: "Your address", value: "1 Example Street, Sampletown, AB1 2CD" });
  d.details = [...d.people.flatMap(p => [{ key: p.key + "_name", label: (p.who || p.role) + " name", value: p.name }, { key: p.key + "_dob", label: (p.who || p.role) + " date of birth", value: p.dob }]), ...d.facts];
  doc = d; original = d.paras.map(p => p.text); texts = original.slice();
  originalValues = Object.fromEntries(d.details.map(x => [x.key, x.value])); values = { ...originalValues }; applied = { ...originalValues };
  $("title").textContent = d.title;

  if (!live && q.get("round")) d.round = Number(q.get("round"));
  if (!live && q.get("loa") === "signed") d.loa_signed = true;
  if (Number.isInteger(d.round) && d.round >= 1) { $("round-n").textContent = String(d.round); $("round").hidden = false; }
  if (!live && q.get("lastround") === "1" && !d.last_changes) d.last_changes = [{ n: d.paras.find(p => p.n > 1).n, before: d.paras.find(p => p.n > 1).text, after: d.paras.find(p => p.n > 1).text.replace(/\.$/, "") + ", as I said." }];
  if (Array.isArray(d.last_changes) && d.last_changes.length) drawLastRound(d);
  if (d.amend_only) { loaDone = true; all(".b-sign, .loawrap").forEach(e => { e.style.display = "none"; }); }
  if (d.loa_signed) loaDone = true;

  if (!d.amend_only && !(live && d.signing_started)) {
    editOnly = true; loaDone = true; amending = true;
    document.body.classList.add("finish-only");
    $("details-sec").before($("boxes-top"));
    all(".b-sign, .loawrap").forEach(e => { e.style.display = "none"; });
  }

  if (params.get("amended") === "1" && d.amended) {
    d.paras.forEach((p, i) => { if (d.amended[String(p.n)] && p.n > 0) texts[i] = d.amended[String(p.n)]; });
    loaDone = true; amending = true;
  }
  if (live && d.signing_started) { loaDone = true; signStep = 2; }
  render(); renderFaq($("faq-list")); startClock(d); guideStart(false);
  if (live && d.signing_started) info("You have already opened your statement to sign, so it cannot be amended here. Please contact us if something is wrong.");
  $("faq-list").addEventListener("toggle", e => { if (e.target.open) track("faq", [...$("faq-list").children].indexOf(e.target)); }, true);
}).catch(() => { if (live) { track("err_link_refused"); refusedPage(); } });

const unsaved = () => Boolean(doc) && $("done").hidden && total() > 0;

function unfinished() {
  if (!live || !doc || !$("done").hidden) return false;
  if (editOnly) return unsaved();
  return unsaved() || (!doc.loa_signed && !loaDone) || signStep !== 2;
}
window.addEventListener("beforeunload", e => {
  if (!unfinished()) return;
  e.preventDefault();
  e.returnValue = "";
});
let lastActive = Date.now(), hiddenAt = 0;
["keydown", "pointerdown", "pointermove", "wheel", "touchstart"].forEach(n => window.addEventListener(n, () => { lastActive = Date.now(); }, { passive: true }));
function checkBuild(idle) {
  if (!live || !builtWith) return;
  fetch("/healthz", { cache: "no-store" }).then(r => {
    const now = r.headers.get("X-Build-Id") || "";
    if (!now || now === builtWith) { $("update").hidden = true; return; }
    if (unsaved()) { $("update").hidden = false; return; }
    if (!document.hidden && !idle) { $("update").hidden = false; return; }
    try { const last = Number(sessionStorage.getItem("amend-applied") || 0); if (Date.now() - last < 60000) return; sessionStorage.setItem("amend-applied", String(Date.now())); } catch (e) {   }
    location.reload();
  }).catch(() => {});
}
$("update-go").addEventListener("click", () => location.reload());
document.addEventListener("visibilitychange", () => {
  if (document.hidden) { hiddenAt = Date.now(); return; }
  const away = hiddenAt > 0 && Date.now() - hiddenAt >= 5 * 60 * 1000; hiddenAt = 0;
  checkBuild(away);
});
setInterval(() => checkBuild(Date.now() - lastActive >= 10 * 60 * 1000), 60 * 1000);

const draw = (cls, ...kids) => { const e = mk("div", cls); e.append(...kids); return e; };
const line = (cls, text) => mk("span", cls, text);
const picLoa = () => draw("g-pic g-doc", line("g-tag", "Sample only"), line("g-h", "General form of authority"),
  line("", "I, Alex Example, instruct my solicitors to act for me."),
  line("", "I agree they may see and discuss the information about my case."),
  line("", "I agree they may ask for my medical records."),
  draw("g-signrow", line("", "Signed"), line("g-sig", "Alex Example"), line("", "1 December")));
const picSign = () => draw("g-pic", line("", "1. Tap the signature box"), draw("g-field", line("g-sig", "Alex Example")), line("", "2. Then press"), line("g-btn", "Complete"));
const picAmend = () => draw("g-pic", draw("", line("", "We met on "), line("g-old", "12 May 2019"), line("", ".")), line("g-arrow", "\u2193 tap it and type the right one"), draw("", line("", "We met on "), line("g-new", "21 May 2019"), line("", ".")));
const GUIDE = [
  { sel: ".b-loa", title: "Start here", text: "Press this to sign your letter of authority. It lets us speak to the court and others for you. It opens in a new tab. It looks like this:", pic: picLoa },
  { sel: ".b-sign", title: "Then sign your statement", text: "When the statement is right, you sign it here. It opens in a new tab.", pic: picSign },

  { sel: ".finish-only #details-sec .bar", title: "Check your details", text: "If a name, date or address here is wrong, type the right one in its box. It changes in the statement too." },
  { sel: ".finish-only #paras", title: "Change what is wrong", text: "Press a highlighted detail to change just that, or press Edit paragraph to change the whole paragraph." },
  { sel: ".b-amend", title: "When you have finished", text: "Change what is wrong in the statement, then press this button to send your changes. We then email you your amended statement to approve and sign: use that one, not the old one.", pic: picAmend },
  { sel: "#dmode", title: "Check your details", text: "If a name, date or address here is wrong, press Edit. A corrected name, date of birth or address changes in the statement too, and we then email you a new statement to sign." },
  { sel: "#clock", title: "Time left", text: "Your link ends at this time. Finish before then." },
  { sel: "#faq .bar", title: "Questions", text: "Answers to common questions are here. Tap a question to open it." },
  { sel: ".cf-ascend", title: "Back to the top", text: "After you scroll down, press this arrow to go back to the top of the page." },
  { sel: ".g-bugs", title: "Bugs & Features", text: "If this page is not working, or you have an idea to make it better, press this. It sends us a picture of the page and your note." },
  { sel: ".g-help", title: "See this again", text: "Press the question mark at any time to see this guide again." },
];
let guide = null;
const guideRing = mk("div", "g-ring"), guideTip = mk("div", "g-tip");

function helpIcon() {
  const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
  Object.entries({ viewBox: "0 0 24 24", width: "24", height: "24", fill: "none", stroke: "currentColor", "stroke-width": "2", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" }).forEach(([k, v]) => svg.setAttribute(k, v));
  [["circle", { cx: "12", cy: "12", r: "10" }], ["path", { d: "M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" }], ["path", { d: "M12 17h.01" }]].forEach(([tag, attrs]) => {
    const e = document.createElementNS(ns, tag); Object.entries(attrs).forEach(([k, v]) => e.setAttribute(k, v)); svg.appendChild(e);
  });
  return svg;
}
const guideHelp = mk("button", "g-help"); guideHelp.append(helpIcon()); guideHelp.type = "button"; guideHelp.setAttribute("aria-label", "Show me how this page works"); guideHelp.title = "Show me how this page works";
guideRing.hidden = guideTip.hidden = true;
document.body.append(guideRing, guideTip, guideHelp);

const bugsButton = mk("button", "g-help g-bugs"); bugsButton.type = "button"; bugsButton.setAttribute("aria-label", "Tell us about a problem with this page"); bugsButton.title = "Tell us about a problem with this page";
document.body.append(bugsButton);
bugsAndFeatures(bugsButton, () => live ? `/api/s/${token}/report` : "", "This is for a problem with this page, or an idea to make it better. To change your statement, use Amend statement instead: we do not change it from here.");

const toTop = mk("button", "cf-ascend"); toTop.append(mk("i")); toTop.firstChild.setAttribute("aria-hidden", "true"); toTop.type = "button"; toTop.setAttribute("aria-label", "Return to top"); toTop.title = "Return to top"; toTop.hidden = true;
document.body.append(toTop);
toTop.addEventListener("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));

function syncTop() { toTop.hidden = !(guide && !guide.solo) && window.scrollY < 300; }
window.addEventListener("scroll", syncTop, { passive: true });
const guideTarget = i => { const t = document.querySelector(GUIDE[i].sel); return t && t.getClientRects().length ? t : null; };
const guideSteps = () => GUIDE.map((_, i) => i).filter(guideTarget);

function guideDraw() {
  const t = guide && !guide.hidden ? guide.solo || guideTarget(guide.i) : null;
  guideRing.hidden = guideTip.hidden = !t;
  if (!t) return;
  const fixed = t === guideHelp || t === bugsButton || t === toTop, x = fixed ? 0 : window.scrollX, y = fixed ? 0 : window.scrollY;
  const r = t.getBoundingClientRect(), step = guide.solo ? NEED_LOA : GUIDE[guide.i], shown = guideSteps();
  guideRing.style.position = guideTip.style.position = fixed ? "fixed" : "absolute";
  Object.assign(guideRing.style, { left: r.left + x - 6 + "px", top: r.top + y - 6 + "px", width: r.width + 12 + "px", height: r.height + 12 + "px" });
  guideTip.textContent = "";
  const at = shown.indexOf(guide.i), foot = mk("div", "g-foot");
  if (at > 0) { const back = mk("button", "btn g-back", "Back"); back.type = "button"; foot.append(back); }
  const next = mk("button", "btn g-next", at === shown.length - 1 ? "Done" : "Next"); next.type = "button";
  foot.append(mk("small", "", (at + 1) + " of " + shown.length), next);
  if (guide.solo) { foot.textContent = ""; const ok = mk("button", "btn g-next", "OK"); ok.type = "button"; foot.append(ok); }
  guideTip.append(mk("b", "", step.title), mk("span", "", step.text), ...(step.pic ? [step.pic()] : []), ...(guide.solo ? [picLoa()] : []), foot);
  const wide = document.documentElement.clientWidth, room = wide - 24, w = Math.min(320, room);
  Object.assign(guideTip.style, { width: w + "px", left: x + Math.max(12, Math.min(r.left, wide - w - 12)) + "px" });

  const h = guideTip.offsetHeight, under = !fixed && r.bottom + y + 16 + h <= document.documentElement.scrollHeight - 8;
  guideTip.style.top = Math.max(8, under ? r.bottom + y + 16 : r.top + y - 16 - h) + "px";
}
function guideShow(i) {
  guide.i = i; guide.hidden = false;
  guideDraw();
  const t = guide.solo || guideTarget(i);
  if (!t || t === guideHelp || t === bugsButton || t === toTop) return;
  const a = t.getBoundingClientRect(), b = guideTip.getBoundingClientRect();
  const top = Math.min(a.top - 6, b.top), tall = Math.max(a.bottom + 6, b.bottom) - top;
  window.scrollTo({ top: window.scrollY + top - Math.max(8, (window.innerHeight - tall) / 2), behavior: "smooth" });
}
const guideSeen = () => { try { return localStorage.getItem("amend-guide-seen") === "1"; } catch (e) { return false; } };
function guideEnd() { guide = null; syncTop(); guideDraw(); try { localStorage.setItem("amend-guide-seen", "1"); } catch (e) {   } track("guide_done"); }
function guideStart(again) {
  if (!doc || !$("done").hidden || (amending && !editOnly) || editing || ended || signStep === 2) return;
  if (!again && (editOnly ? guideSeen() : loaDone)) return;
  const first = guideSteps()[0];
  guide = { i: first, real: !loaDone, hidden: false };
  track(again ? "help" : "guide_start");
  syncTop();
  guideShow(first);
}
guideHelp.addEventListener("click", e => { e.stopPropagation(); guideStart(true); });
document.addEventListener("click", e => {
  if (!guide || guideHelp.contains(e.target) || tabModal.contains(e.target)) return;
  if (guide.solo) {
    if (!guide.solo.contains(e.target)) { e.preventDefault(); e.stopImmediatePropagation(); }
    guide = null; return guideDraw();
  }
  if (e.target.closest && e.target.closest(".g-back")) {
    e.preventDefault(); e.stopImmediatePropagation(); track("guide_back");
    return guideShow(guideSteps().filter(i => i < guide.i).pop() || 0);
  }
  e.preventDefault(); e.stopImmediatePropagation();
  const next = guideSteps().find(i => i > guide.i);
  if (next === undefined) return guideEnd();
  guideShow(next);
}, true);
const guideRefit = () => { if (guide) requestAnimationFrame(guideDraw); };
window.addEventListener("resize", guideRefit, { passive: true });
new ResizeObserver(guideRefit).observe(document.body);
