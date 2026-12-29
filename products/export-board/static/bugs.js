"use strict";

(() => {
  const errors = [];
  const keep = m => { errors.push(String(m).slice(0, 300)); if (errors.length > 10) errors.shift(); };
  window.addEventListener("error", e => keep(e.message));
  window.addEventListener("unhandledrejection", e => keep("Unhandled: " + e.reason));
  const make = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
  const press = (text, act) => { const b = make("button", "btn", text); b.type = "button"; b.onclick = act; return b; };
  const IMAGE_MAX = 3500000;
  let library;

  const load = () => library || (library = new Promise((done, failed) => {
    const s = make("script"); s.src = "/page-picture.js";
    s.onload = () => done(window.modernScreenshot);
    s.onerror = () => { library = null; failed(new Error("not loaded")); };
    document.head.append(s);
  }));
  async function picture() {
    const lib = await load();
    const url = await lib.domToPng(document.documentElement, {
      width: window.innerWidth, height: window.innerHeight, scale: 1,
      font: false,
      backgroundColor: getComputedStyle(document.body).backgroundColor, features: { restoreScrollPosition: true },
    });
    const img = new Image(); img.src = url; await img.decode();
    return img;
  }
  function icon() {
    const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
    Object.entries({ viewBox: "0 0 24 24", width: "22", height: "22", fill: "none", stroke: "currentColor", "stroke-width": "2", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" }).forEach(([k, v]) => svg.setAttribute(k, v));
    ["M12 20v-9", "M14 7a4 4 0 0 1 4 4v3a6 6 0 0 1-12 0v-3a4 4 0 0 1 4-4z", "M14.12 3.88 16 2", "M21 21a4 4 0 0 0-3.81-4", "M21 5a4 4 0 0 1-3.55 3.97", "M22 13h-4", "M3 21a4 4 0 0 1 3.81-4", "M3 5a4 4 0 0 0 3.55 3.97", "M6 13H2", "m8 2 1.88 1.88", "M9 7.13V6a3 3 0 1 1 6 0v1.13"]
      .forEach(d => { const p = document.createElementNS(ns, "path"); p.setAttribute("d", d); svg.append(p); });
    return svg;
  }

  window.bugsAndFeatures = (button, address, hint) => {
    const box = make("dialog", "bugs"); document.body.append(box);
    button.prepend(icon());
    button.addEventListener("click", async () => {
      if (button.disabled) return;
      button.disabled = true;
      let img = null;
      try { img = await picture(); } catch (e) { keep("picture: " + e); }
      button.disabled = false;
      open(img);
    });
    function open(img) {
      const marks = [], canvas = make("canvas"), ctx = canvas.getContext("2d");
      function draw() {
        ctx.drawImage(img, 0, 0);
        ctx.strokeStyle = "#e7000b"; ctx.lineCap = ctx.lineJoin = "round"; ctx.lineWidth = Math.max(3, canvas.width * 0.004);
        marks.forEach(points => {
          ctx.beginPath(); points.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
          if (points.length === 1) ctx.lineTo(points[0][0] + 0.1, points[0][1]);
          ctx.stroke();
        });
      }
      const kinds = make("div", "bugs-kinds"), radios = [["bug", "Something is wrong"], ["feature", "I would like something new"]].map(([value, words], i) => {
        const r = make("input"); r.type = "radio"; r.name = "bugs-kind"; r.value = value; r.checked = !i;
        const l = make("label"); l.append(r, words); kinds.append(l); return r;
      });
      const note = make("textarea"); note.rows = 3; note.maxLength = 1000;
      const label = make("label", "bugs-note", "What would you like to tell us?"); label.append(note);
      const said = make("p", "bugs-said"); said.setAttribute("role", "alert");
      const row = make("div", "bugs-row"), cancel = press("Cancel", () => box.close()), send = press("Send", go);
      row.append(cancel, send);
      const title = make("h2", "", "Bugs & Features"); title.id = "bugs-title"; box.setAttribute("aria-labelledby", "bugs-title");
      box.replaceChildren(title, make("p", "bugs-hint", hint));
      let withPicture = null;
      if (img) {
        canvas.width = img.naturalWidth; canvas.height = img.naturalHeight; draw();
        canvas.setAttribute("role", "img"); canvas.setAttribute("aria-label", "A picture of this page. Draw on it to show what you mean.");
        const at = e => { const r = canvas.getBoundingClientRect(); return [(e.clientX - r.left) * canvas.width / r.width, (e.clientY - r.top) * canvas.height / r.height]; };
        let now = null;
        canvas.onpointerdown = e => { canvas.setPointerCapture(e.pointerId); now = [at(e)]; marks.push(now); draw(); };
        canvas.onpointermove = e => { if (now) { now.push(at(e)); draw(); } };
        canvas.onpointerup = canvas.onpointercancel = () => { now = null; };
        withPicture = make("input"); withPicture.type = "checkbox"; withPicture.checked = true;
        const tick = make("label"); tick.append(withPicture, "Send this picture of the page. You can draw on it.");
        const tools = make("div", "bugs-tools"); tools.append(tick, press("Undo", () => { marks.pop(); draw(); }));
        const frame = make("div", "bugs-frame"); frame.append(canvas);
        withPicture.onchange = () => { frame.hidden = !withPicture.checked; };
        box.append(tools, frame);
      }
      box.append(kinds, label, said, row);
      box.showModal();

      async function go() {
        const url = address();
        let image = "";
        if (withPicture && withPicture.checked) { const data = canvas.toDataURL("image/png"); image = data.slice(data.indexOf(",") + 1); }
        if (!image && !note.value.trim()) { said.textContent = "Please write a note first."; return; }
        if (image.length > IMAGE_MAX) { said.textContent = "The picture is too big to send. Please untick it and send your note."; return; }
        if (!url) return finished("This is a practice page, so nothing was sent.");
        send.disabled = true; said.textContent = "";
        try {
          const res = await fetch(url, { method: "POST", redirect: "manual", headers: { "Content-Type": "application/json" }, body: JSON.stringify({
            kind: radios.find(r => r.checked).value, note: note.value.trim(), image, errors, browser: navigator.userAgent.slice(0, 400),
            theme: matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light", width: window.innerWidth, height: window.innerHeight,
          }) });
          if (!res.ok) throw new Error("status " + res.status);
          finished("Sent. Thank you.");
        } catch (e) {
          said.textContent = "That could not be sent. Please try again, or contact us.";
          send.disabled = false;
        }
      }
      function finished(words) {
        const line = make("p", "", words); line.setAttribute("role", "status");
        const end = make("div", "bugs-row"), ok = press("OK", () => box.close()); end.append(ok);
        box.replaceChildren(title, line, end); ok.focus();
      }
    }
  };
})();
