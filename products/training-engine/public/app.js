
(() => {
  const $ = (id) => document.getElementById(id);

  const EMBED = !!window.__TRAINING_EMBED__;
  const BASE = window.__TRAINING_BASE__ || "";
  const lifecycle = new AbortController();

  const overlayRoot = () => (EMBED && document.getElementById("demoGameOverlays")) || document.body;

  let meta = {};

  let currentHintTarget = null;
  let previousNextStep = null;

  let spotlightEl = null, spotlightHoleEl = null, spotlightCaptionEl = null;
  function ensureSpotlight() {
    if (spotlightEl) return;
    spotlightEl = document.createElement("div");
    spotlightEl.className = "hint-spotlight";
    spotlightHoleEl = document.createElement("div");
    spotlightHoleEl.className = "hint-spotlight-hole";
    spotlightCaptionEl = document.createElement("div");
    spotlightCaptionEl.className = "hint-spotlight-caption";
    spotlightEl.appendChild(spotlightHoleEl);
    spotlightEl.appendChild(spotlightCaptionEl);
    overlayRoot().appendChild(spotlightEl);
  }

  function positionSpotlight(el, caption) {
    ensureSpotlight();
    const r = el.getBoundingClientRect();
    const pad = 6;
    spotlightHoleEl.style.top = (r.top - pad) + "px";
    spotlightHoleEl.style.left = (r.left - pad) + "px";
    spotlightHoleEl.style.width = (r.width + pad * 2) + "px";
    spotlightHoleEl.style.height = (r.height + pad * 2) + "px";
    spotlightCaptionEl.textContent = caption || "";
    spotlightCaptionEl.hidden = !caption;

    const headerEl = document.querySelector("header");
    const minTop = headerEl ? headerEl.getBoundingClientRect().bottom + 8 : 8;
    const captionTop = r.bottom + pad + 10;
    const fitsBelow = captionTop + 60 < window.innerHeight;
    spotlightCaptionEl.style.top = (fitsBelow ? captionTop : Math.max(minTop, r.top - pad - 70)) + "px";
    spotlightCaptionEl.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 328)) + "px";
    spotlightEl.classList.add("visible");
  }

  function hideSpotlight() {
    if (spotlightEl) spotlightEl.classList.remove("visible");
  }

  window.addEventListener("resize", () => {
    if (currentHintTarget && spotlightEl && spotlightEl.classList.contains("visible")) {

      const el = document.querySelector(currentHintTarget);
      if (el) positionSpotlight(el, spotlightCaptionEl.textContent);
    }
  }, { signal: lifecycle.signal });

  function dismissHint() {
    if (!currentHintTarget) return;
    clearHintHighlight();
    tutorialActive = false;
  }

  document.addEventListener("click", (event) => {
    if (!currentHintTarget) return;
    const target = document.querySelector(currentHintTarget);

    if (target && (target === event.target || target.contains(event.target))) return;

    if (event.target.closest && event.target.closest(".modal-backdrop")) return;
    dismissHint();
  }, { capture: true, signal: lifecycle.signal });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && currentHintTarget) dismissHint();
  }, { signal: lifecycle.signal });

  function clearHintHighlight() {
    if (!currentHintTarget) return;
    currentHintTarget = null;
    hideSpotlight();
  }

  function showHint() {
    const c = activeCard();
    if (!c || c.closedAs || !c.waiting) return;
    const selector = "#clientDraftSendBtn";
    const caption = "Your turn: read the draft, then press Send.";
    const el = document.querySelector(selector);

    if (!el || !el.offsetParent || el.closest(".fw-away")) return;
    clearHintHighlight();
    currentHintTarget = selector;
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    setTimeout(() => positionSpotlight(el, caption), 260);
  }

  let tutorialActive = true;

  function maybeShowTutorialHint() {
    if (tutorialActive && !playing) showHint();
  }

  let queue = Promise.resolve();
  function send(action) {
    queue = queue.then(() => post(action)).catch(() => {});
    return queue;
  }
  async function post(action) {
    let res;
    try {
      res = await fetch(BASE + "api/action", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(action),
      });
    } catch {

      markSessionStale();
      return;
    }
    if (res.status === 401 || res.status === 403) {
      markSessionStale();
      return;
    }
    if (!(res.headers.get("content-type") || "").includes("application/json")) {

      markSessionStale();
      return;
    }
    if (!res.ok) {
      $("statusText").textContent = "The server rejected that action (" + res.status + ").";
      return;
    }
    apply(await res.json());
    return true;
  }

  const BANNER_POLL_MS = 30000;
  const BANNER_WARN_BEFORE_MS = 5 * 60000;

  function compareBuildId(baseline, buildId) {
    if (!buildId) return { baseline, changed: false };
    if (baseline === null) return { baseline: buildId, changed: false };
    return { baseline, changed: buildId !== baseline };
  }

  function nextBannerState(current, signal) {

    if (current === "session-stale") return current;
    if (signal.kind === "stale") return "session-stale";
    let next = current;
    if (signal.versionChanged && next === "none") next = "new-version";
    if (typeof signal.sessionExpiresAt === "number") {
      const remaining = signal.sessionExpiresAt - signal.now;
      if (remaining <= 0) return "session-stale";
      if (remaining <= BANNER_WARN_BEFORE_MS && (next === "none" || next === "session-expiring-soon")) {
        next = "session-expiring-soon";
      }
    }
    return next;
  }

  let bannerState = "none";
  let bannerBaselineBuildId = null;
  let bannerExpiresAt = null;

  function formatClock(ms) {
    return new Date(ms).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  }

  function renderBanner() {

    if (EMBED) return;
    const update = $("updateBanner");
    const stale = $("sessionStaleBanner");
    if (!update || !stale) return;
    const showStale = bannerState === "session-stale";
    const showUpdate = bannerState === "new-version" || bannerState === "session-expiring-soon";
    const layoutChanged = update.hidden === showUpdate || stale.hidden === showStale;
    update.hidden = !showUpdate;
    stale.hidden = !showStale;
    if (showUpdate) {
      update.querySelector(".refresh-banner-text").textContent = bannerState === "new-version"
        ? "A new version of the Training Guide is available."
        : "Your session expires around " + (bannerExpiresAt ? formatClock(bannerExpiresAt) : "soon") + ". Refresh to stay logged in.";
    }

    if (layoutChanged) window.dispatchEvent(new Event("resize"));
  }

  function applyBannerSignal(signal) {
    const next = nextBannerState(bannerState, signal);
    if (next !== bannerState) {
      bannerState = next;
      document.querySelectorAll(".refresh-banner-note").forEach((n) => { n.hidden = true; });
    }
    renderBanner();
  }

  function markSessionStale() {
    applyBannerSignal({ kind: "stale" });
  }

  async function pollVersion() {
    if (bannerState === "session-stale") return;
    try {
      const res = await fetch(BASE + "api/version", { cache: "no-store" });
      if (res.status === 401 || res.status === 403) { markSessionStale(); return; }
      if (!(res.headers.get("content-type") || "").includes("application/json")) {
        markSessionStale();
        return;
      }
      const body = await res.json();
      const compared = compareBuildId(bannerBaselineBuildId, body.buildId);
      bannerBaselineBuildId = compared.baseline;
      if (typeof body.sessionExpiresAt === "number") bannerExpiresAt = body.sessionExpiresAt;
      applyBannerSignal({
        kind: "poll",
        versionChanged: compared.changed,
        sessionExpiresAt: typeof body.sessionExpiresAt === "number" ? body.sessionExpiresAt : null,
        now: Date.now(),
      });
    } catch {

      markSessionStale();
    }
  }

  function refreshFromBanner() {
    location.reload();
  }

  document.querySelectorAll(".refresh-banner button").forEach((b) => b.addEventListener("click", refreshFromBanner));
  pollVersion();
  const pollTimer = setInterval(pollVersion, BANNER_POLL_MS);

  if (EMBED) {
    window.__TRAINING_DESTROY__ = () => {
      lifecycle.abort();
      clearInterval(pollTimer);
      delete window.__TRAINING_DESTROY__;
    };
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) pollVersion();
  }, { signal: lifecycle.signal });

  const CRM_MAP_KEY = "crmClients";
  const CRM = EMBED ? location.origin : "";
  function crmMap() {
    try { return JSON.parse(sessionStorage.getItem(CRM_MAP_KEY) || "{}"); } catch { return {}; }
  }
  function crmSave(map) {
    try { sessionStorage.setItem(CRM_MAP_KEY, JSON.stringify(map)); } catch {   }
  }
  const crmPending = new Set();
  async function crmPost(path, body) {
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    });
    if (!res.ok) throw new Error(String(res.status));
    return res.json();
  }

  function crmTellPage() {
    window.dispatchEvent(new Event("caseforge:assignment-changed"));
  }

  async function crmFind(email) {
    try {
      const res = await fetch("/api/clients/search?q=" + encodeURIComponent(email));
      if (!res.ok) return null;
      const body = await res.json();
      const hit = (body.results || []).find((r) => String(r.email_primary || "").toLowerCase() === email.toLowerCase());
      return hit ? String(hit.matter_id) : null;
    } catch { return null; }
  }

  function crmSync(board) {
    if (!CRM) return;
    const cards = (board && board.cards) || [];
    const map = crmMap();
    for (const card of cards) {
      if (map[card.id] || crmPending.has(card.id) || !card.email) continue;
      const d = card.details || {};
      crmPending.add(card.id);
      crmFind(card.email).then((found) => found ? { matter_id: found } : crmPost("/api/new-client", {
        first_name: d.first, last_name: d.last, email: card.email,
        category: "nmo_cao", by: "Training game", stub_details: card.details || undefined
      })).then((made) => {
        const next = crmMap();
        next[card.id] = String(made.matter_id);
        crmSave(next);
        crmTellPage();
      }).catch(() => {}).finally(() => crmPending.delete(card.id));
    }
    const live = new Set(cards.map((c) => c.id));
    for (const [cardId, matterId] of Object.entries(map)) {
      if (live.has(cardId)) continue;
      const next = crmMap();
      delete next[cardId];
      crmSave(next);
      crmPost("/api/clients/removed", {
        action: "remove", matter_id: matterId, by: "Training game",
        typed_name: "training game", reason: "case removed in the training game"
      }).then(crmTellPage).catch(() => {});
    }
  }
  if (EMBED) {

    const inboxHeading = document.querySelector('[data-window="inbox"] .panel-title');
    const plus = $("newMatterBtn");
    if (inboxHeading && plus) inboxHeading.appendChild(plus);
  }

  function openCrmBeside() {
    const w = Math.floor(screen.availWidth / 2);
    const features = `left=${screen.availLeft + w},top=${screen.availTop},width=${w},height=${screen.availHeight}`;
    window.open(CRM + "/", "caseforge-demo-crm", features);
  }
  const openCrmBtn = $("openCrmBtn");

  if (openCrmBtn && CRM && !EMBED) {
    openCrmBtn.hidden = false;
    openCrmBtn.addEventListener("click", openCrmBeside);
  }

  function apply(payload) {
    const patches = payload.patches || {};
    const focused = document.activeElement && document.activeElement.closest("[data-tray-act]");
    const focusOn = focused && [focused.dataset.trayId, focused.dataset.trayAct];
    for (const [id, p] of Object.entries(patches)) {
      if (EMBED && (id === "__body__" || id === "__html__")) continue;
      const el = id === "__body__" ? document.body
        : id === "__html__" ? document.documentElement
        : $(id);
      if (!el) continue;
      if ("html" in p) el.innerHTML = p.html;
      else if ("text" in p) el.textContent = p.text;
      el.className = p.cls;
      if (p.attrs) for (const [k, v] of Object.entries(p.attrs)) el.setAttribute(k, v);
      if (p.style !== undefined) el.style.cssText = p.style;
      if ("value" in p && el.value !== p.value && el !== document.activeElement) el.value = p.value;
      if ("checked" in p) el.checked = p.checked;
      if ("disabled" in p) el.disabled = p.disabled;
      if ("hidden" in p) el.hidden = p.hidden;
    }
    meta = payload.meta || meta;
    if (meta.focus) { const f = $(meta.focus); if (f) f.focus(); }
    (meta.downloads || []).forEach(download);

    if (meta.buildSha) {
      const badge = $("buildBadge");
      if (badge) badge.textContent = "Build " + meta.buildSha.slice(0, 7);
    }
    if (meta.nextStep !== previousNextStep) {
      clearHintHighlight();
      previousNextStep = meta.nextStep;
      maybeShowTutorialHint();
    }
    renderBoard(meta.board);
    pruneCaseEvents(meta.board);
    crmSync(meta.board);
    updateControls();
    drawTokens();
    renderTrays();
    drawProgress();
    showActiveInExplorer();
    if (focusOn) {
      const again = [...document.querySelectorAll("[data-tray-act]")].find((b) => b.dataset.trayId === focusOn[0] && b.dataset.trayAct === focusOn[1]);
      if (again) again.focus();
    }
    if (!meta.caseflow) showNextCard();

    const said = $("statusText");
    if (EMBED && said && meta.stepInfo && said.textContent === meta.stepInfo.explain) said.textContent = "";
    if (EMBED) window.dispatchEvent(new CustomEvent("caseforge-demo-changed"));
  }

  window.trainingApi = {

    act: (action) => send(action),

    state: () => fetch(BASE + "api/state").then((r) => r.json()),
  };

  function escHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
    ));
  }

  function download(d) {
    const bin = atob(d.b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const url = URL.createObjectURL(new Blob([bytes], { type: d.type || "application/octet-stream" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = d.name || "download";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  }

  function on(id, type, fn) { const el = $(id); if (el) el.addEventListener(type, fn); }

  function selectRow(row) {
    send({ type: "select-email", id: row.dataset.emailId });
  }

  on("emailRows", "click", (event) => {
    const control = event.target.closest("[data-tray-act]");
    if (control) { pressTray(control.dataset.trayId, control.dataset.trayAct); return; }
    const del = event.target.closest("[data-delete-email]");
    if (del) { send({ type: "delete-email", id: del.dataset.deleteEmail }); return; }
    const row = event.target.closest("[data-email-id]");
    if (row) selectRow(row);
  });
  on("emailRows", "keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const row = event.target.closest("[data-email-id]");
    if (!row) return;
    event.preventDefault();
    selectRow(row);
  });

  on("message", "click", (event) => {
    const preview = event.target.closest("[data-preview-name]");
    if (preview) send({ type: "preview-name", name: preview.dataset.previewName });
  });

  on("explorerTree", "click", (event) => {
    const extract = event.target.closest("[data-extract-zip]");
    if (extract) { send({ type: "extract-zip", id: extract.dataset.extractZip }); return; }
    const preview = event.target.closest("[data-preview-node]");
    if (preview) { send({ type: "preview-node", id: preview.dataset.previewNode }); return; }
    const toggle = event.target.closest("[data-toggle-folder]");
    if (toggle) { send({ type: "toggle-folder", id: toggle.dataset.toggleFolder }); return; }
    const folderLine = event.target.closest("[data-drop-folder]");
    if (folderLine) { send({ type: "select-folder", id: folderLine.dataset.dropFolder }); return; }
    const caseLine = event.target.closest("[data-case-email]");
    if (caseLine) send({ type: "select-email", id: caseLine.dataset.caseEmail });
  });
  on("explorerTree", "keydown", (event) => {
    const folderLine = event.target.closest("[data-drop-folder]");
    if (!folderLine) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      send({ type: "select-folder", id: folderLine.dataset.dropFolder });
    } else if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      event.preventDefault();
      send({ type: "toggle-folder", id: folderLine.dataset.dropFolder });
    }
  });

  on("newMatterBtn", "click", () => send({ type: "new-matter" }).then((applied) => { if (applied) resumeCaseflow(); }));
  on("hintToggleBtn", "click", () => {
    tutorialActive = true;
    showHint();
  });

  on("stageJumpMenu", "toggle", (event) => {
    const menu = event.target;
    if (event.newState !== "open") return;
    const button = $("stageJumpBtn").getBoundingClientRect();
    menu.style.width = button.width + "px";
    menu.style.left = button.left + "px";
    const below = window.innerHeight - button.bottom - 12;
    const up = below < menu.offsetHeight && button.top > below;
    menu.style.maxHeight = Math.max(120, up ? button.top - 12 : below) + "px";
    menu.style.top = (up ? Math.max(8, button.top - 4 - menu.offsetHeight) : button.bottom + 4) + "px";
    menu.querySelector("button").focus();
  });
  on("stageJumpMenu", "keydown", (event) => {
    const items = [...$("stageJumpMenu").querySelectorAll("button")];
    const at = items.indexOf(document.activeElement);
    const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    items[(to + items.length) % items.length].focus();
  });
  on("stageJumpMenu", "click", (event) => {
    const item = event.target.closest("[data-stage]");
    if (!item) return;
    $("stageJumpMenu").hidePopover();
    goToStage(item.dataset.stage, item.textContent);
  });
  async function goToStage(value, name) {

    jumping = true;
    updateControls();
    $("statusText").textContent = `Moving to: ${name}. The step now running finishes first.`;
    const moved = await pauseRunning() && await send({ type: "stage-jump", value });
    jumping = false;
    updateControls();
    $("statusText").textContent = moved ? `Moved to: ${name}.` : "The demo is still part-way through a step. Try again in a moment.";
    if (!moved) return;
    await new Promise((resolve) => setTimeout(resolve, JUMP_READ_PAUSE_MS));
    resumeCaseflow();
  }
  for (const [id, auto] of [["addAutoClientBtn", true], ["addManualClientBtn", false]]) {
    on(id, "click", async () => {
      const buttons = [$("addAutoClientBtn"), $("addManualClientBtn")];
      buttons.forEach((b) => { b.disabled = true; });
      const result = await addClient(auto);
      buttons.forEach((b) => { b.disabled = false; });
      if (result === "full") $("statusText").textContent = "The demo Inbox is full (6 clients). Remove a client first.";
      if (result === "busy") $("statusText").textContent = "The demo is still part-way through a step. Try again in a moment.";
    });
  }
  on("sortFoldersBtn", "click", () => send({ type: "sort-folders" }));
  on("resetAllBtn", "click", () => {
    if (confirm("Reset all training data? This clears every matter on this device and cannot be undone.")) {
      send({ type: "reset-all" });
    }
  });

  on("clientDraftSendBtn", "click", () => {

    const btn = $("clientDraftSendBtn");
    if (btn) btn.disabled = true;
    send({ type: "draft-send" }).then((applied) => {
      if (!applied && btn) btn.disabled = false;
      else resumeCaseflow();
    });
  });

  on("modalCloseBtn", "click", () => send({ type: "modal-close" }));
  on("modalBackdrop", "click", (event) => {
    if (event.target === $("modalBackdrop")) send({ type: "modal-close" });
  });
  on("modalBody", "click", (event) => {
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if ($("modalBackdrop").classList.contains("visible")) { send({ type: "modal-close" }); return; }
  }, { signal: lifecycle.signal });

  const THEME_KEY = "caseforge-training-theme-v1";

  function setFavicon(mode) {
    const link = document.querySelector('link[rel="icon"][type="image/svg+xml"]');
    if (!link || !link.dataset) return;
    const next = mode === "dark" ? link.dataset.dark : link.dataset.light;
    if (next && link.href.indexOf(next) === -1) link.href = next;
  }

  function storedThemePref() {
    try {
      return localStorage.getItem(THEME_KEY) || "auto";
    } catch (err) {
      return "auto";
    }
  }

  function applyTheme(pref) {
    const systemDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
    const mode = pref === "auto" ? (systemDark ? "dark" : "light") : pref;
    document.documentElement.setAttribute("data-theme", mode);
    document.documentElement.dataset.themePref = pref;
    setFavicon(mode);
    document.querySelectorAll(".theme-btn").forEach((b) => {
      const active = b.dataset.t === pref;
      b.classList.toggle("active", active);
      b.setAttribute("aria-pressed", String(active));
    });
  }

  if (EMBED) {

    document.querySelectorAll(".theme-group").forEach((g) => { g.hidden = true; });
  } else applyTheme(storedThemePref());

  if (!EMBED) document.querySelectorAll(".theme-btn").forEach((b) => {
    b.addEventListener("click", () => {
      const pref = b.dataset.t;
      try {
        localStorage.setItem(THEME_KEY, pref);
      } catch (err) {

      }
      applyTheme(pref);
    });
  });

  if (!EMBED) window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if (storedThemePref() === "auto") applyTheme("auto");
  });

  const boardEl = $("caseBoardColumns");
  const card = {
    root: $("stepCard"), title: $("stepCardTitle"), label: $("stepCardLabel"), why: $("stepCardWhy"), real: $("stepCardReal"), close: $("stepCardClose")
  };
  let cardHidden = false;
  const CARD_TITLES = { auto: "What the system just did", human: "Your turn", closed: "Closed", done: "Finished", stuck: "Caseflow stopped", none: "Nothing open" };
  let playing = false;
  let busy = false;

  function renderBoard(board) {
    if (!boardEl || !board) return;
    const before = new Map();
    boardEl.querySelectorAll("[data-chip]").forEach((el) => before.set(el.dataset.chip, el.getBoundingClientRect()));
    const byColumn = {};
    board.cards.forEach((card) => { (byColumn[card.column] = byColumn[card.column] || []).push(card); });
    boardEl.innerHTML = board.columns.map((col, i) => {
      const cards = byColumn[col.key] || [];
      const chips = cards.map((c) => {
        const tip = escHtml(c.name) + (c.waiting ? ", waiting for you" : "");
        return `<button type="button" class="board-chip" data-chip="${escHtml(c.id)}" data-waiting="${c.waiting}" data-active="${c.active}" data-closed="${c.closedAs ? "true" : "false"}" title="${tip}" aria-label="${tip}"><span class="client-token" data-token="${c.token}" aria-hidden="true"></span></button>`;
      }).join("");
      return `<div class="board-col" data-col="${escHtml(col.key)}" data-empty="${cards.length ? "false" : "true"}">
        <div class="board-col-head"><span class="board-col-number">${i + 1}</span>${cards.length ? `<span class="board-col-count">${cards.length}</span>` : ""}</div>
        <div class="board-col-main"><span class="board-col-label">${escHtml(col.label)}</span><div class="board-col-body">${chips}</div></div>
      </div>`;
    }).join("");
    boardEl.querySelectorAll("[data-chip]").forEach((el) => {
      el.addEventListener("click", () => send({ type: "select-email", id: el.dataset.chip }));
      const was = before.get(el.dataset.chip);
      if (!was || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
      const now = el.getBoundingClientRect();
      const dx = was.left - now.left;
      const dy = was.top - now.top;
      if (dx || dy) {
        el.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "none" }], { duration: 650, easing: "ease-in-out" });
      }
    });
  }

  const CURSOR_SVG = '<svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true"><path d="M5 3l14 8-6 1.8L10.5 19z" fill="#fff" stroke="#1b1d22" stroke-width="1.6" stroke-linejoin="round"/></svg>';
  function flyOne(label, toId, duration) {

    if (document.hidden) return Promise.resolve();
    const dest = document.querySelector('[data-node-id="' + toId + '"]');
    const source = document.querySelector("[data-incoming-attachment-id], #zipAttachment") || $("message");
    if (!dest || !source) return Promise.resolve();
    dest.scrollIntoView({ block: "nearest" });
    return flyPath(label, source.getBoundingClientRect(), dest, duration);
  }

  function flyPath(label, from, dest, duration) {
    const to = dest.getBoundingClientRect();
    const x0 = from.left + 24, y0 = from.top + 18;
    const x1 = to.left + Math.min(40, to.width / 2), y1 = to.top + to.height / 2;
    const dx = x1 - x0, dy = y1 - y0;
    const flyer = document.createElement("div");
    flyer.className = "flyer";
    flyer.textContent = label;
    flyer.style.left = x0 + 14 + "px";
    flyer.style.top = y0 + 10 + "px";
    const pointer = document.createElement("div");
    pointer.className = "demo-pointer";
    pointer.innerHTML = CURSOR_SVG;
    pointer.style.left = x0 + "px";
    pointer.style.top = y0 + "px";
    const root = overlayRoot();
    root.appendChild(flyer);
    root.appendChild(pointer);
    flyer.style.opacity = "0";
    dest.classList.add("drop-target");
    const ease = "cubic-bezier(.45,.05,.25,1)";
    duration = paced(duration);
    const grab = paced(260), drop = paced(320);
    const total = grab + duration + drop;
    const keep = { fill: "forwards", easing: ease };

    const pointerMotion = pointer.animate([
      { transform: "translate(-36px, 30px) scale(1)", opacity: 0, offset: 0 },
      { transform: "translate(0, 0) scale(1)", opacity: 1, offset: grab * 0.6 / total },
      { transform: "translate(0, 0) scale(0.82)", opacity: 1, offset: grab / total },
      { transform: `translate(${dx}px, ${dy}px) scale(0.82)`, opacity: 1, offset: (grab + duration) / total },
      { transform: `translate(${dx}px, ${dy}px) scale(1)`, opacity: 1, offset: (grab + duration + drop * 0.5) / total },
      { transform: `translate(${dx + 30}px, ${dy + 24}px) scale(1)`, opacity: 0, offset: 1 }
    ], { duration: total, ...keep });

    flyer.animate([
      { transform: "translate(0, 0) scale(1)", opacity: 0, offset: 0 },
      { transform: "translate(0, 0) scale(1)", opacity: 0, offset: grab * 0.6 / total },
      { transform: "translate(0, 0) scale(1.04)", opacity: 1, offset: grab / total },
      { transform: `translate(${dx}px, ${dy}px) scale(1.04)`, opacity: 1, offset: (grab + duration) / total },
      { transform: `translate(${dx}px, ${dy}px) scale(0.6)`, opacity: 0, offset: (grab + duration + drop * 0.6) / total },
      { transform: `translate(${dx}px, ${dy}px) scale(0.6)`, opacity: 0, offset: 1 }
    ], { duration: total, ...keep });
    const ripple = document.createElement("div");
    ripple.className = "demo-ripple";
    ripple.style.left = x1 + "px";
    ripple.style.top = y1 + "px";
    const rippleTimer = setTimeout(() => {
      root.appendChild(ripple);
      dest.classList.add("flash");
      ripple.animate([{ transform: "translate(-50%, -50%) scale(0.2)", opacity: 0.7 }, { transform: "translate(-50%, -50%) scale(2.4)", opacity: 0 }], { duration: 520, easing: "ease-out" });
    }, grab + duration);
    const done = () => {
      clearTimeout(rippleTimer);
      flyer.remove();
      pointer.remove();
      setTimeout(() => { ripple.remove(); dest.classList.remove("flash", "drop-target"); }, 300);
    };

    const timeout = new Promise((resolve) => setTimeout(resolve, total + 400));
    return Promise.race([pointerMotion.finished, timeout]).then(done, done);
  }

  async function flyChip(event) {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    if (event.moves && event.moves.length) {
      const duration = event.moves.length > 1 ? 650 : 1000;
      for (const move of event.moves) await flyOne(move.file, move.toId, duration);
      return;
    }
    if (event.toId) await flyOne((event.files && event.files[0]) || "Document", event.toId, 1000);
  }

  function showCard(event) {
    if (!card.root || cardHidden) return;
    card.root.hidden = false;
    card.root.dataset.kind = event.kind;
    card.title.textContent = event.title || CARD_TITLES[event.kind] || "";
    card.label.textContent = event.label || "";
    card.why.textContent = event.explain || "";
    card.why.hidden = !event.explain;
    if (card.real) { card.real.textContent = event.real || ""; card.real.hidden = !event.real; }
  }

  function showNextCard() {
    const info = meta.stepInfo;
    if (!info) {
      if (EMBED) showCard({ kind: "none", label: "Add a client to see what happens at each step." });
      else if (card.root) card.root.hidden = true;
      return;
    }
    if (info.closed) return showCard({ kind: "closed", label: "This case is closed.", explain: info.explain });
    if (info.done) return showCard({ kind: "done", label: "The case is concluded.", explain: info.explain });
    const manual = !info.human && !autoFor(activeCard());
    const label = manual ? "This client is on Manual: open them in the CRM and run this step on their Case Flow tab." : info.label;
    showCard({ kind: info.human ? "human" : "auto", title: info.human ? "Your turn" : "Next", label, explain: info.explain, real: info.real });
  }

  async function runUnit() {
    cardHidden = false;
    const cards = (meta.board && meta.board.cards) || [];
    if (cards.length && !cards.some((c) => c.active)) await send({ type: "select-email", id: cards[0].id });
    clearHintHighlight();
    const ok = await send({ type: "caseflow-next" });
    const event = meta.caseflow;
    if (!ok || !event) { showCard({ kind: "stuck", label: "Could not reach the server.", explain: "" }); return null; }
    showCard(event);
    const active = activeCard();
    if (active && event.kind === "auto") recordEvent(active.id, event.step, "auto", event.label);
    if (event.kind === "auto") await flyChip(event);

    if (event.kind === "auto" || event.kind === "human") {
      const sent = await autoSendIfSafe();
      if (sent) {
        const done = { ...event, kind: "auto", title: "What the system just did", label: event.kind === "auto" ? `${event.label.replace(/\s*Nothing has been sent\.?$/i, "")} ${sent.label}` : sent.label, explain: "This email is on the send gate's safelist, so it is sent automatically, whether Case flow is Auto or Manual. Every other email waits for a person to press Send." };
        showCard(done);
        return done;
      }
    }
    if (event.kind === "human") showHint();
    return event;
  }

  const AUTO_SEND_DRAFT_KINDS = ["client", "docusign", "revision"];

  const AUTO_READ_PAUSE_MS = 2500;
  async function autoSendIfSafe() {
    const c = activeCard();
    if (!c || !c.waiting || !c.draft) return null;
    const safelist = AUTO_SEND_DRAFT_KINDS.includes(String(c.draft.type).replace(/-\d+$/, ""));
    if (!safelist && !runsItself(c)) return null;
    if (!safelist) {
      await new Promise((resolve) => setTimeout(resolve, paced(AUTO_READ_PAUSE_MS)));

      const still = activeCard();
      if (!still || !runsItself(still) || still.id !== c.id || !still.waiting || !still.draft) return null;
    }
    const label = safelist ? `Sent automatically: ${c.draft.subject}.` : `Sent by Case flow (Auto): ${c.draft.subject}.`;
    const ok = await send({ type: "draft-send" });
    if (!ok) return null;
    recordEvent(c.id, c.step, "auto", label);
    return { label };
  }

  function resumeCaseflow() {
    const c = activeCard();
    if (c && runsItself(c) && !c.closedAs && !c.waiting) play();
  }

  let autoRun = true;

  const cardAuto = {};
  const cardPaused = {};
  const cardSpeed = {};
  const undoneEvents = {};
  let runningId = null;
  let jumping = false;
  const speedOf = (id) => cardSpeed[id] || 1;

  function paced(ms) {
    const c = activeCard();
    return ms / speedOf(c && c.id);
  }
  const runsItself = (c) => autoFor(c) && !cardPaused[c.id];
  function autoFor(card) {
    return card && Object.prototype.hasOwnProperty.call(cardAuto, card.id) ? cardAuto[card.id] : autoRun;
  }

  const modePill = document.createElement("button");
  modePill.type = "button";
  modePill.className = "mode-pill";
  modePill.setAttribute("role", "switch");
  modePill.innerHTML = '<span data-side="auto" aria-hidden="true">Auto</span><span data-side="manual" aria-hidden="true">Manual</span>';
  modePill.addEventListener("click", () => {
    autoRun = !autoRun;
    Object.keys(cardAuto).forEach((id) => { delete cardAuto[id]; });
    if (!autoRun) playing = false;
    paintModePill();
    window.dispatchEvent(new CustomEvent("training-demo-mode", { detail: { auto: autoRun } }));
    if (autoRun) resumeCaseflow();
  });
  function paintModePill() {
    modePill.setAttribute("aria-checked", String(autoRun));
    modePill.setAttribute("aria-label", `Case flow mode: ${autoRun ? "Auto" : "Manual"}`);
    modePill.title = `${autoRun ? "Auto: Case flow runs by itself" : "Manual: nothing runs until you press a button"}. Click to switch to ${autoRun ? "Manual" : "Auto"}.`;
  }
  if (EMBED) {

    paintModePill();
  }
  const caseEvents = {};
  function recordEvent(cardId, step, kind, label) {
    const list = (caseEvents[cardId] = caseEvents[cardId] || []);
    list.push({ at: new Date().toISOString(), step: step || "", kind, label: label || "" });
    delete undoneEvents[cardId];
    if (list.length > 200) list.shift();
    try { sessionStorage.setItem("crmCaseEvents", JSON.stringify(caseEvents)); } catch (err) {   }
  }
  try { Object.assign(caseEvents, JSON.parse(sessionStorage.getItem("crmCaseEvents") || "{}")); } catch (err) {   }

  function pruneCaseEvents(board) {
    if (!board) return;
    const live = new Set(board.cards.map((c) => c.id));
    let changed = false;
    Object.keys(caseEvents).forEach((id) => { if (!live.has(id)) { delete caseEvents[id]; changed = true; } });
    if (changed) { try { sessionStorage.setItem("crmCaseEvents", JSON.stringify(caseEvents)); } catch (err) {   } }
  }

  async function selectCase(cardId) {
    const active = activeCard();
    if (!active || active.id !== cardId) await send({ type: "select-email", id: cardId });
  }

  if (EMBED) {
    window.__trainingDemo = {
      cards() {
        const map = crmMap();
        return ((meta.board && meta.board.cards) || []).map((c) => ({ ...c, matterId: map[c.id] || undefined, mode: Object.prototype.hasOwnProperty.call(cardAuto, c.id) ? (cardAuto[c.id] ? "auto" : "manual") : undefined }));
      },
      cardForMatter(matterId) {
        return this.cards().find((c) => c.matterId === String(matterId)) || null;
      },
      events(cardId) { return (caseEvents[cardId] || []).slice(); },
      async run(cardId) {
        if (busy) return null;
        busy = true;
        try {
          await selectCase(cardId);
          const event = await runUnit();
          return event ? { kind: event.kind, label: event.label || "" } : null;
        } finally {
          busy = false;
        }
      },
      async send(cardId) {
        await selectCase(cardId);
        const card = activeCard();
        const label = card && card.draft ? card.draft.subject : "the email";
        const ok = await send({ type: "draft-send" });
        if (ok) {
          recordEvent(cardId, card ? card.step : "", "human", `Sent: ${label}.`);
          resumeCaseflow();
        }
        return Boolean(ok);
      },
      setAuto(on) {
        autoRun = Boolean(on);
        if (!autoRun) playing = false;
        paintModePill();
      },
      auto() { return autoRun; },

      setCardAuto(cardId, on) {
        setCardMode(cardId, Boolean(on));
        const c = activeCard();
        if (c && c.id === cardId) resumeCaseflow();
      }
    };
  }

  const JUMP_READ_PAUSE_MS = 2500;

  async function pauseRunning() {
    playing = false;
    for (let waited = 0; busy && waited < 30000; waited += 200) await new Promise((resolve) => setTimeout(resolve, 200));
    return !busy;
  }

  async function addClient(auto) {
    const cardsNow = () => (meta.board && meta.board.cards) || [];
    if (cardsNow().length >= 6) return "full";
    if (!await pauseRunning()) return "busy";
    const before = new Set(cardsNow().map((c) => c.id));
    const applied = await send({ type: "new-matter" });
    const fresh = applied ? cardsNow().find((c) => !before.has(c.id)) : null;
    if (!fresh) return "full";
    cardAuto[fresh.id] = Boolean(auto);

    showNextCard();
    renderTrays();
    resumeCaseflow();
    return "ok";
  }

  async function play() {
    if (busy) return;
    const start = activeCard();
    busy = true;
    playing = true;
    runningId = start ? start.id : null;
    renderTrays();
    let moved = false;
    try {
      while (playing) {
        const event = await runUnit();
        if (!event || event.kind !== "auto") break;
        await new Promise((resolve) => setTimeout(resolve, paced(250)));
        const c = activeCard();
        if (c && runningId && c.id !== runningId) { moved = true; break; }
      }
    } finally {
      playing = false;
      busy = false;
      runningId = null;
      renderTrays();
    }
    if (moved) resumeCaseflow();
  }

  const TRAY_ICONS = {
    "stage-back": '<polygon points="19 20 9 12 19 4 19 20"/><line x1="5" x2="5" y1="19" y2="5"/>',
    "step-back": '<polygon points="11 19 2 12 11 5 11 19"/><polygon points="22 19 13 12 22 5 22 19"/>',
    play: '<polygon points="6 3 20 12 6 21 6 3"/>',
    pause: '<rect x="14" y="4" width="4" height="16" rx="1"/><rect x="6" y="4" width="4" height="16" rx="1"/>',
    "step-forward": '<polygon points="13 19 22 12 13 5 13 19"/><polygon points="2 19 11 12 2 5 2 19"/>',
    "stage-forward": '<polygon points="5 4 15 12 5 20 5 4"/><line x1="19" x2="19" y1="5" y2="19"/>',
    remove: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  };
  const SPEEDS = [1, 2, 0.5];

  const ANIMALS = [
    '<path d="M12 5c.67 0 1.35.09 2 .26 1.78-2 5.03-2.84 6.42-2.26 1.4.58-.42 7-.42 7 .57 1.07 1 2.24 1 3.44C21 17.9 16.97 21 12 21s-9-3-9-7.56c0-1.25.5-2.4 1-3.44 0 0-1.89-6.42-.5-7s4.72.23 6.5 2.23A9 9 0 0 1 12 5" /><path d="M8 14v.5" /><path d="M16 14v.5" /><path d="M11.25 16.25h1.5L12 17z" />',
    '<path d="M11.25 16.25h1.5L12 17z" /><path d="M16 14v.5" /><path d="M4.42 11.247A13.2 13.2 0 0 0 4 14.556C4 18.728 7.582 21 12 21s8-2.272 8-6.444a11.7 11.7 0 0 0-.493-3.309" /><path d="M8 14v.5" /><path d="M8.5 8.5c-.384 1.05-1.083 2.028-2.344 2.5-1.931.722-3.576-.297-3.656-1-.113-.994 1.177-6.53 4-7 1.923-.321 3.651.845 3.651 2.235A7.5 7.5 0 0 1 14 5.277c0-1.39 1.844-2.598 3.767-2.277 2.823.47 4.113 6.006 4 7-.08.703-1.725 1.722-3.656 1-1.261-.472-1.855-1.45-2.239-2.5" />',
    '<path d="M13 16a3 3 0 0 1 2.24 5" /><path d="M18 12h.01" /><path d="M18 21h-8a4 4 0 0 1-4-4 7 7 0 0 1 7-7h.2L9.6 6.4a1 1 0 1 1 2.8-2.8L15.8 7h.2c3.3 0 6 2.7 6 6v1a2 2 0 0 1-2 2h-1a3 3 0 0 0-3 3" /><path d="M20 8.54V4a2 2 0 1 0-4 0v3" /><path d="M7.612 12.524a3 3 0 1 0-1.6 4.3" />',
    '<path d="M16 7h.01" /><path d="M3.4 18H12a8 8 0 0 0 8-8V7a4 4 0 0 0-7.28-2.3L2 20" /><path d="m20 7 2 .5-2 .5" /><path d="M10 18v3" /><path d="M14 17.75V21" /><path d="M7 18a6 6 0 0 0 3.84-10.61" />',
    '<path d="M6.5 12c.94-3.46 4.94-6 8.5-6s6.06 2.54 7 6c-.94 3.47-3.44 6-7 6s-7.56-2.53-8.5-6" /><path d="M18 12v.5" /><path d="M16 17.93a9.77 9.77 0 0 1 0-11.86" /><path d="M7 10.67C7 8 5.58 5.97 2.73 5.5c-1 1.5-1 5 .23 6.5-1.24 1.5-1.24 5-.23 6.5C5.58 18.03 7 16 7 13.33" /><path d="M10.46 7.26C10.2 5.88 9.17 4.24 8 3h5.8a2 2 0 0 1 1.98 1.67l.23 1.4" /><path d="m16.01 17.93-.23 1.4A2 2 0 0 1 13.8 21H9.5a5.96 5.96 0 0 0 1.49-3.98" />',
    '<path d="m12 10 2 4v3a1 1 0 0 0 1 1h2a1 1 0 0 0 1-1v-3a8 8 0 1 0-16 0v3a1 1 0 0 0 1 1h2a1 1 0 0 0 1-1v-3l2-4z" /><path d="M4.82 7.9 8 10" /><path d="M15.18 7.9 12 10" /><path d="M16.93 10H20a2 2 0 0 1 0 4H2" />',
  ];
  function drawTokens() {
    document.querySelectorAll(".client-token:empty").forEach((el) => {
      el.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ANIMALS[Number(el.dataset.token) % ANIMALS.length]}</svg>`;
    });
  }

  function drawProgress() {
    const c = activeCard();
    const state = c && (meta.controls || {})[c.id];
    const figure = document.querySelector("#checklist .progress-head span:last-child");
    const fill = document.querySelector("#checklist .progress-fill");
    if (!EMBED || !state || !figure || !fill) return;
    figure.textContent = `${state.percent}%`;
    fill.style.width = `${state.percent}%`;
  }

  let shownInExplorer = null;
  function showActiveInExplorer() {
    const c = activeCard();
    if ((c && c.id) === shownInExplorer) return;
    shownInExplorer = c && c.id;
    const line = document.querySelector("#explorerTree .client-line.active");
    const box = line && line.closest(".demo-scroll");
    if (box) box.scrollTo({ top: box.scrollTop + line.getBoundingClientRect().top - box.getBoundingClientRect().top - 8 });
  }

  let lift = null;
  const inboxRows = () => [...$("emailRows").querySelectorAll("[data-email-id]")];
  function placeFor(y) {
    const rows = inboxRows().filter((r) => r.dataset.emailId !== lift.id);
    const at = rows.findIndex((r) => {
      const tray = r.nextElementSibling;
      const top = r.getBoundingClientRect().top;
      const bottom = (tray && tray.classList.contains("email-tray") ? tray : r).getBoundingClientRect().bottom;
      return y < (top + bottom) / 2;
    });
    return at < 0 ? rows.length : at;
  }
  function markPlace() {
    inboxRows().forEach((r) => { delete r.dataset.lifted; delete r.dataset.dropBefore; if (r.nextElementSibling) delete r.nextElementSibling.dataset.dropAfter; });
    if (!lift || !lift.moved) return;
    const all = inboxRows();
    const mine = all.find((r) => r.dataset.emailId === lift.id);
    if (mine) mine.dataset.lifted = "true";
    const rows = all.filter((r) => r !== mine);
    if (rows[lift.to]) rows[lift.to].dataset.dropBefore = "true";
    else if (rows.length && rows[rows.length - 1].nextElementSibling) rows[rows.length - 1].nextElementSibling.dataset.dropAfter = "true";
  }
  if (EMBED) {
    on("emailRows", "pointerdown", (event) => {
      const row = event.target.closest("[data-email-id]");
      if (!row || event.button !== 0 || event.target.closest("button")) return;
      lift = { id: row.dataset.emailId, y: event.clientY, moved: false, to: 0 };
    });
    document.addEventListener("pointermove", (event) => {
      if (!lift) return;
      if (event.buttons === 0) { lift = null; markPlace(); return; }
      if (!lift.moved && Math.abs(event.clientY - lift.y) < 6) return;
      lift.moved = true;
      lift.to = placeFor(event.clientY);
      markPlace();
    }, { signal: lifecycle.signal });
    document.addEventListener("pointerup", () => {
      const done = lift;
      lift = null;
      markPlace();
      if (!done || !done.moved) return;

      const swallow = (event) => { event.stopPropagation(); event.preventDefault(); };
      window.addEventListener("click", swallow, { capture: true, once: true });
      setTimeout(() => window.removeEventListener("click", swallow, { capture: true }), 0);
      send({ type: "move-email", id: done.id, to: done.to });
    }, { signal: lifecycle.signal });
    on("emailRows", "keydown", (event) => {
      const row = event.target.closest("[data-email-id]");
      const by = { ArrowUp: -1, ArrowDown: 1 }[event.key];
      if (!row || !event.altKey || !by) return;
      event.preventDefault();
      const id = row.dataset.emailId;
      const to = inboxRows().indexOf(row) + by;
      if (to < 0 || to >= inboxRows().length) return;
      send({ type: "move-email", id, to }).then(() => {
        const again = inboxRows().find((r) => r.dataset.emailId === id);
        if (again) again.querySelector(".email-main").focus();
      });
    });
  }

  let askingToRemove = null;

  function trayHtml(c) {
    const id = escHtml(c.id);
    const name = escHtml(c.name);
    const state = (meta.controls || {})[c.id] || { back: 0, again: 0, percent: 0, finished: false };
    if (askingToRemove === c.id) {
      return `<span class="tray-ask">Remove ${name}?</span><button type="button" class="tray-word tray-yes" data-tray-id="${id}" data-tray-act="remove-yes">Remove</button><button type="button" class="tray-word" data-tray-id="${id}" data-tray-act="remove-no">Keep</button>`;
    }
    const icon = (act, label, off, drawn = act) => `<button type="button" class="tray-btn" data-tray-id="${id}" data-tray-act="${act}" title="${label}" aria-label="${label}: ${name}"${off ? " disabled" : ""}><svg viewBox="0 0 24 24" fill="${act === "remove" ? "none" : "currentColor"}" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${TRAY_ICONS[drawn]}</svg></button>`;
    const running = playing && runningId === c.id;
    const auto = autoFor(c);
    return icon("stage-back", "Back one stage", !state.back) + icon("step-back", "Back one step", !state.back)
      + icon("play", running ? "Pause" : "Play", state.finished && !running, running ? "pause" : "play")
      + icon("step-forward", "Forward one step", state.finished && !state.again) + icon("stage-forward", "Forward one stage", state.finished && !state.again)
      + `<button type="button" class="tray-word" data-tray-id="${id}" data-tray-act="speed" title="Speed: press to change" aria-label="Speed ${speedOf(c.id)} times: ${name}">${speedOf(c.id)}x</button>`
      + `<button type="button" class="tray-word" role="switch" aria-checked="${auto}" data-tray-id="${id}" data-tray-act="mode" title="${auto ? "Auto: the case runs by itself" : "Manual: the case waits for you"}. Press to change." aria-label="Runs by itself: ${name}">${auto ? "Auto" : "Manual"}</button>`
      + `<span class="tray-percent" title="How much of the case is done">${state.percent}%</span>` + icon("remove", "Remove this client");
  }

  function renderTrays() {
    const rows = $("emailRows");
    if (!EMBED || !rows) return;
    for (const c of (meta.board && meta.board.cards) || []) {
      const row = [...rows.querySelectorAll("[data-email-id]")].find((r) => r.dataset.emailId === c.id);
      if (!row) continue;
      let tray = row.nextElementSibling;
      if (!tray || !tray.classList.contains("email-tray")) {
        tray = document.createElement("div");
        tray.className = "email-tray";
        tray.setAttribute("role", "group");
        row.after(tray);
      }
      tray.setAttribute("aria-label", `Controls for ${c.name}`);
      tray.dataset.active = String(c.active);
      const html = trayHtml(c);
      if (tray.dataset.drawn !== html) { tray.innerHTML = html; tray.dataset.drawn = html; }
    }
    if (lift) markPlace();
  }

  function setCardMode(id, auto) {
    cardAuto[id] = auto;
    cardPaused[id] = false;
    if (!auto && runningId === id) playing = false;
    showNextCard();
    renderTrays();
    window.dispatchEvent(new CustomEvent("caseforge-demo-changed"));
  }

  function travelEvents(id, travel) {
    if (!travel) return;
    const list = (caseEvents[id] = caseEvents[id] || []);
    const undone = (undoneEvents[id] = undoneEvents[id] || []);
    for (let i = 0; i > travel.listed && list.length; i--) undone.push(list.pop());
    for (let i = 0; i < travel.listed && undone.length; i++) list.push(undone.pop());
    for (const e of travel.events || []) recordEvent(id, e.step, "auto", e.label);
  }

  async function pressTray(id, act) {
    const c = ((meta.board && meta.board.cards) || []).find((x) => x.id === id);
    if (!c) return;
    if (act === "remove" || act === "remove-no") { askingToRemove = act === "remove" ? id : null; return renderTrays(); }
    if (act === "remove-yes") {
      askingToRemove = null;
      if (runningId === id) await pauseRunning();
      await send({ type: "delete-email", id });
      return;
    }
    if (act === "speed") {
      cardSpeed[id] = SPEEDS[(SPEEDS.indexOf(speedOf(id)) + 1) % SPEEDS.length];
      return renderTrays();
    }
    if (act === "mode") {
      setCardMode(id, !autoFor(c));
      if (c.active) resumeCaseflow();
      return;
    }
    const wasRunning = playing && runningId === id;
    if (act !== "play" || wasRunning) cardPaused[id] = true;
    if (!await pauseRunning()) { $("statusText").textContent = "The demo is still part-way through a step. Try again in a moment."; return; }
    if (act === "play") {
      if (wasRunning) return renderTrays();
      cardPaused[id] = false;
      await selectCase(id);
      return play();
    }
    if (act !== "step-forward") {
      await send({ type: act, id });
      return travelEvents(id, meta.travel);
    }
    if (((meta.controls || {})[id] || {}).again) {
      await send({ type: "step-again", id });
      return travelEvents(id, meta.travel);
    }
    busy = true;
    try {
      await selectCase(id);
      const now = activeCard();
      if (now && now.waiting && now.draft) {
        const { step, draft } = now;
        if (await send({ type: "draft-send" })) recordEvent(id, step, "human", `Sent: ${draft.subject}.`);
      } else await runUnit();
    } finally {
      busy = false;
      renderTrays();
    }
  }

  const intake = { closeSelect: $("closeSelect") };
  let closeOptionsFor = null;
  const CLOSE_OPTIONS = { concluded: "Concluded" };

  function activeCard() {
    return ((meta.board && meta.board.cards) || []).find((c) => c.active) || null;
  }

  function updateControls() {
    const c = activeCard();

    const jump = $("stageJumpBtn");
    if (jump) {
      jump.disabled = !c || jumping;
      jump.title = c ? "Moves the selected client's case straight to a later stage." : "Add a client first.";
    }
    if (!intake.closeSelect) return;
    const optionsKey = c ? (c.closedAs ? "closed:" + c.closedAs : "open") : "none";
    if (optionsKey !== closeOptionsFor) {
      closeOptionsFor = optionsKey;
      intake.closeSelect.innerHTML = c && c.closedAs
        ? `<option value="">Closed: ${escHtml(CLOSE_OPTIONS[c.closedAs])}</option><option value="open">Reopen case</option>`
        : '<option value="">Close case&hellip;</option>' + Object.entries(CLOSE_OPTIONS).map(([k, v]) => `<option value="${k}">${v}</option>`).join("");
    }
    intake.closeSelect.disabled = !c;
  }

  on("closeSelect", "change", async () => {
    const kind = intake.closeSelect.value;
    if (!kind) return;
    await send({ type: "close-case", kind });
  });
  on("stepCardClose", "click", () => {
    cardHidden = true;
    if (card.root) card.root.hidden = true;
  });

  fetch(BASE + "api/state")
    .then((res) => res.json())
    .then(apply)
    .then(() => resumeCaseflow())
    .catch(() => { $("statusText").textContent = "Could not reach the training server."; });
})();
