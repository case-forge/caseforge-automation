
(function () {
  "use strict";
  var POLL_MS = 60 * 1000;
  var STALE_MS = 2 * 60 * 60 * 1000;
  var COLUMNS = ["referred", "contacted", "ws", "filed"];
  var etag = "";
  var busy = false;
  var current = null;
  var sort = null;
  var which = "current";
  var loadedBuild = "";
  var failures = 0;
  var expired = false;
  var $ = function (id) { return document.getElementById(id); };
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var fullDate = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", day: "numeric", month: "long", year: "numeric" });
  var clock = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

  function parse(iso) {
    return /^\d{4}-\d{2}-\d{2}$/.test(iso || "") ? new Date(iso + "T12:00:00Z") : null;
  }

  function dayLabel(d) {
    return String(d.getUTCDate()).padStart(2, "0") + " " + MONTHS[d.getUTCMonth()];
  }
  function cell(iso) {
    var td = document.createElement("td");
    var d = parse(iso);
    if (d) {
      td.className = "done";
      td.textContent = dayLabel(d);
      td.title = fullDate.format(d);
      td.setAttribute("aria-label", fullDate.format(d));
    } else {
      td.className = "empty";
      td.textContent = "–";
      td.setAttribute("aria-label", "Not yet");
    }
    return td;
  }

  function tag(row) {
    if (row.status === "dropped_out" || row.badge !== "new") return null;
    var span = document.createElement("span");
    span.className = "tag new";
    span.textContent = "New";
    return span;
  }
  var monthName = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", month: "long", year: "numeric" });
  var monthKey = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/London", year: "numeric", month: "2-digit" });

  function months() {
    var key = monthKey.format(new Date()).slice(0, 7);
    var y = Number(key.slice(0, 4));
    var m = Number(key.slice(5, 7));
    function at(year, month) {
      var d = new Date(Date.UTC(year, month - 1, 15, 12));
      return { key: monthKey.format(d).slice(0, 7), name: monthName.format(d) };
    }
    return { current: at(y, m), previous: at(m === 1 ? y - 1 : y, m === 1 ? 12 : m - 1) };
  }
  function menu() {
    var m = months();
    var select = $("month");
    select.replaceChildren();
    [["current", "Current: " + m.current.name], ["previous", "Previous: " + m.previous.name]].forEach(function (o) {
      var option = document.createElement("option");
      option.value = o[0];
      option.textContent = o[1];
      if (o[0] === which) option.selected = true;
      select.appendChild(option);
    });
  }
  function inMonth(rows) {
    var key = months()[which].key;
    return rows.filter(function (r) { return String(r.referred || "").slice(0, 7) === key; });
  }

  function sorted(rows) {
    if (!sort) return rows.slice();
    var sign = sort.dir === "asc" ? 1 : -1;
    var key = sort.key;
    function name(r) { return String(r.client || ""); }
    return rows.slice().sort(function (a, b) {
      var x = String(a[key] || "");
      var y = String(b[key] || "");
      var order = key === "client" ? x.localeCompare(y, "en-GB", { numeric: true, sensitivity: "base" }) : (x < y ? -1 : x > y ? 1 : 0);
      return order !== 0 ? sign * order : name(a).localeCompare(name(b), "en-GB", { numeric: true, sensitivity: "base" });
    });
  }
  function headings() {
    document.querySelectorAll("th[data-key]").forEach(function (th) {
      var on = sort && sort.key === th.getAttribute("data-key");
      th.setAttribute("aria-sort", on ? (sort.dir === "asc" ? "ascending" : "descending") : "none");
      th.querySelector(".arrow").textContent = on ? (sort.dir === "asc" ? "\u25B2" : "\u25BC") : "";
    });
  }
  function draw(data) {
    current = data;
    menu();
    headings();
    var body = $("rows");
    body.replaceChildren();
    sorted(inMonth(data.rows || [])).forEach(function (row) {
      var tr = document.createElement("tr");
      var th = document.createElement("th");
      th.scope = "row";
      if (row.status === "dropped_out") {
        tr.className = "dropped";
        th.title = "Dropped out";
      }
      th.appendChild(document.createTextNode(String(row.client || "")));
      var t = tag(row);
      if (t) th.appendChild(t);
      tr.appendChild(th);
      COLUMNS.forEach(function (key) { tr.appendChild(cell(row[key])); });
      body.appendChild(tr);
    });
    var has = inMonth(data.rows || []).length > 0;
    $("empty").textContent = "No clients were referred in " + months()[which].name + ".";

    $("scroll").hidden = false;
    $("empty").hidden = has;
    $("loading").hidden = true;
    $("error").hidden = true;
    var made = data.generated_at ? new Date(data.generated_at) : null;
    if (made && !isNaN(made)) {
      $("updated").textContent = "Updated " + clock.format(made) + " (checked " + clock.format(new Date()) + ")";
      var old = Date.now() - made.getTime() > STALE_MS;
      $("stale").hidden = !old;
      if (old) $("stale").textContent = "The board has not been updated since " + clock.format(made) + ". Please check back later.";
    } else {
      $("updated").textContent = "";
      $("stale").hidden = true;
    }
  }

  function classify(res, loadedId) {
    var status = res.status;
    if (res.type === "opaqueredirect") return "expired";
    if (status === 401 || status === 403) return "expired";
    if (status === 304 || status === 200) {
      if (status === 200 && String(res.headers.get("Content-Type") || "").toLowerCase().indexOf("application/json") !== 0) return "expired";
      var id = res.headers.get("X-Build-Id") || "";
      return loadedId && id && id !== loadedId ? "new-version" : "ok";
    }
    return "unreachable";
  }
  function show(id, on) { $(id).hidden = !on; }
  function banners(kind) {
    if (kind === "expired") expired = true;
    show("signin", expired);
    show("reconnecting", !expired && failures >= 2);
  }

  var openedAt = Date.now();
  var hiddenAt = 0;
  var cameBackAfterAway = false;
  var JUST_OPENED_MS = 60 * 1000;
  var AWAY_MS = 5 * 60 * 1000;

  var IDLE_APPLY_MS = 10 * 60 * 1000;
  var lastActive = Date.now();
  ["keydown", "pointerdown", "pointermove", "wheel", "touchstart"].forEach(function (name) {
    window.addEventListener(name, function () { lastActive = Date.now(); }, { passive: true });
  });
  function safeToApply() {
    return document.hidden || cameBackAfterAway || Date.now() - openedAt < JUST_OPENED_MS || Date.now() - lastActive >= IDLE_APPLY_MS;
  }
  function applyUpdate() {
    try {
      var last = Number(sessionStorage.getItem("board-applied") || 0);
      if (Date.now() - last < 60 * 1000) return;
      sessionStorage.setItem("board-applied", String(Date.now()));
    } catch (e) {   }
    location.reload();
  }
  function retrySoon() { if (failures === 1) setTimeout(function () { load(false); }, 10 * 1000); }
  function load(manual) {
    if (busy) return;
    busy = true;
    var button = $("refresh");
    if (manual) { button.disabled = true; button.textContent = "Checking…"; }
    var headers = etag ? { "If-None-Match": etag } : {};
    fetch("/data.json", { cache: "no-store", credentials: "same-origin", redirect: "manual", headers: headers })
      .then(function (res) {
        var kind = classify(res, loadedBuild);
        if (kind === "expired") { banners("expired"); return null; }
        if (kind === "unreachable") throw new Error("status " + res.status);
        failures = 0;
        banners("ok");
        if (!loadedBuild) loadedBuild = res.headers.get("X-Build-Id") || "";
        show("update", kind === "new-version" || !$("update").hidden);
        if (kind === "new-version" && safeToApply()) { applyUpdate(); return null; }
        cameBackAfterAway = false;
        if (res.status === 304) { $("updated").textContent = $("updated").textContent.replace(/\(checked [^)]*\)/, "(checked " + clock.format(new Date()) + ")"); return null; }
        etag = res.headers.get("ETag") || "";
        return res.json();
      })
      .then(function (data) { if (data) draw(data); })
      .catch(function () { failures += 1; banners("unreachable"); $("loading").hidden = true; $("error").hidden = current !== null; retrySoon(); })
      .then(function () { busy = false; button.disabled = false; button.textContent = "Refresh"; });
  }
  document.querySelectorAll("th[data-key] .sort").forEach(function (button) {
    button.addEventListener("click", function () {
      var key = button.parentNode.getAttribute("data-key");
      var first = key === "client" ? "asc" : "desc";
      var second = first === "asc" ? "desc" : "asc";
      if (!sort || sort.key !== key) sort = { key: key, dir: first };
      else if (sort.dir === first) sort = { key: key, dir: second };
      else sort = null;
      if (current) draw(current);
    });
  });
  $("month").addEventListener("change", function () { which = $("month").value === "previous" ? "previous" : "current"; if (current) draw(current); });
  $("refresh").addEventListener("click", function () { etag = ""; load(true); });
  $("update-go").addEventListener("click", function () { location.reload(); });
  $("signin-go").addEventListener("click", function () { location.reload(); });
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      hiddenAt = Date.now();
      if (!$("update").hidden) applyUpdate();
      return;
    }
    cameBackAfterAway = hiddenAt > 0 && Date.now() - hiddenAt >= AWAY_MS;
    hiddenAt = 0;
    load(false);
  });
  setInterval(function () { if (!document.hidden) load(false); }, POLL_MS);
  load(false);
})();

const toTop = document.createElement("button");
toTop.className = "cf-ascend";
toTop.type = "button";
toTop.title = "Return to top";
toTop.setAttribute("aria-label", "Return to top");
toTop.hidden = true;
toTop.append(document.createElement("i"));
toTop.firstChild.setAttribute("aria-hidden", "true");
document.body.append(toTop);
const tableBox = document.getElementById("scroll");
const syncTop = () => { toTop.hidden = window.scrollY < 300 && tableBox.scrollTop < 300; };
window.addEventListener("scroll", syncTop, { passive: true });
tableBox.addEventListener("scroll", syncTop, { passive: true });
toTop.addEventListener("click", () => { tableBox.scrollTo({ top: 0, behavior: "smooth" }); window.scrollTo({ top: 0, behavior: "smooth" }); });

bugsAndFeatures(document.getElementById("bugs"), () => "/report", "Tell us about a problem with this page, or something you would like it to do.");
