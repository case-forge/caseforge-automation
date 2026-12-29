"use strict";

const MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December";
const DAY = "\\d{1,2}(?:st|nd|rd|th)?";

function detectors(cfg) {
  const esc = s => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const list = a => (a || []).filter(Boolean).map(esc).join("|");
  const d = [

    { kind: "withheld", label: "Address", re: /\baddress withheld\b/gi },
    { kind: "address", label: "Your address", re: /(?<=^I, [^,]+?,? (?:of|live at|lives at) ).+?(?=,? (?:do|will) say as follows)/g },
    { kind: "name", label: "Your name", re: /(?<=^I, )[^,]+?(?=,? (?:of|live at|lives at) )/g },
    { kind: "address", label: "Address", re: /\[[^\]]*address[^\]]*\]/gi },
    { kind: "ref", label: "Crime reference", re: /\b[A-Z]{2}\/\d{6}\/\d{2}\b/g },
    { kind: "ref", label: "Crime reference", re: /(?<=CRIME REF:?\s*[–-]?\s*)\d{8,14}/gi },
    { kind: "dob", label: "Date of birth", re: /\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b/g },
    { kind: "date", label: "Date", re: new RegExp(`\\b${DAY}(?: of)? (?:${MONTHS}) \\d{4}\\b`, "g") },
    { kind: "date", label: "Date", re: new RegExp(`\\b(?:${MONTHS}) \\d{4}\\b`, "g") },
    { kind: "date", label: "Date", re: new RegExp(`\\b${DAY} (?:${MONTHS})\\b`, "g") },
    { kind: "date", label: "Year", re: /(?<!\bAct )\b(?:19|20)\d{2}\b/gi },
    { kind: "order", label: "Order asked for", re: /\b(?:non-molestation order|prohibited steps order|occupation order|child arrangements order|NMO|PSO)\b/gi },

    { kind: "rel", label: "The relationship: change it if you were married", re: /\b(?:intimate relationship(?: for a significant \w+(?: of time)?)?|IR(?: for a significant period)?|[Mm]arried|[Mm]arriage|civil partnership)\b/g },
    { kind: "drink", label: "Drink or drugs", scope: "respondent", re: /\b(?:alcoholics?|alcoholism|alcohol|drugs?|drug (?:user|addict)|addicted|addiction|cocaine|cannabis|heroin|substance misuse)\b/gi },
    { kind: "work", label: "Work", scope: "parties", re: /\b(?:works?|worked|working|employed)\s+(?:as|at|for|in)\s+[^.,;]+|\b(?:unemployed|self-employed|retired)\b/gi },
  ];
  if (list(cfg.names)) d.push({ kind: "name", label: "Name", re: new RegExp(`\\b(?:${list(cfg.names)})\\b`, "g") });
  if (list(cfg.occupations)) d.push({ kind: "work", label: "Work", scope: "parties", re: new RegExp(`\\b(?:${list(cfg.occupations)})\\b`, "gi") });
  return d;
}

function sentences(text) {
  const out = []; let at = 0;
  for (const m of text.matchAll(/[^.!?]+(?:[.!?]+|$)\s*/g)) {
    const s = m.index, e = s + m[0].length;
    out.push({ s, e, about: /\bRespondent\b|^\s*(?:He|She)\b/.test(m[0]), mine: /\b(?:I|my|me)\b/.test(m[0]) });
    at = e;
  }
  return out;
}

function detect(text, cfg) {
  const taken = [];
  const sent = sentences(text);
  detectors(cfg).forEach(d => {
    for (const m of text.matchAll(d.re)) {
      const s = m.index, e = s + m[0].length;
      if (!m[0].trim()) continue;
      if (d.scope === "respondent" && !sent.some(x => x.about && s >= x.s && s < x.e)) continue;
      if (d.scope === "parties" && !sent.some(x => (x.about || x.mine) && s >= x.s && s < x.e)) continue;
      if (!taken.some(t => s < t.e && e > t.s)) taken.push({ s, e, kind: d.kind, label: d.label });
    }
  });
  return taken.sort((a, b) => a.s - b.s);
}

const isDeleted = t => !t.trim() || /^\s*delete\.?\s*$/i.test(t);

function assemble(doc, texts, signature) {
  const out = [{ kind: "head", text: doc.title }];
  let n = 0;
  doc.paras.forEach((p, i) => {
    if (p.lead) out.push({ kind: "lead", text: texts[i].trim() || doc.paras[i].text });
    else if (p.kind === "heading") out.push({ kind: "heading", text: texts[i] });
    else if (p.kind === "sub") { if (!isDeleted(texts[i])) out.push({ kind: "sub", label: p.label, text: texts[i].trim() }); }
    else if (!isDeleted(texts[i])) out.push({ kind: "para", n: ++n, text: texts[i].trim() });
  });
  out.push({ kind: "truth", text: doc.truth });
  out.push({ kind: "sign", text: signature ? `Signed: ${signature.name}      Date: ${signature.date}` : "Signed:      Date:" });
  return out;
}

function diffWords(a, b) {
  const x = a.split(/(\s+)/).filter(Boolean), y = b.split(/(\s+)/).filter(Boolean);
  const L = Array.from({ length: x.length + 1 }, () => new Uint16Array(y.length + 1));
  for (let i = x.length - 1; i >= 0; i--) for (let j = y.length - 1; j >= 0; j--) L[i][j] = x[i] === y[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  const out = []; let i = 0, j = 0;
  const push = (t, s) => { const last = out[out.length - 1]; if (last && last.t === t) last.s += s; else out.push({ t, s }); };
  while (i < x.length && j < y.length) { if (x[i] === y[j]) { push("same", x[i]); i++; j++; } else if (L[i + 1][j] >= L[i][j + 1]) push("del", x[i++]); else push("ins", y[j++]); }
  while (i < x.length) push("del", x[i++]);
  while (j < y.length) push("ins", y[j++]);
  return out;
}

if (typeof module !== "undefined") module.exports = { detect, isDeleted, assemble, diffWords };
