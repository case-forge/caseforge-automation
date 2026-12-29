"use strict";

function renderFaq(host) {
  return fetch("/faq.json").then(r => r.json()).then(list => {
    host.textContent = "";
    list.forEach((x, i) => {
      const d = document.createElement("details"); d.className = "qa";
      const s = document.createElement("summary"); s.textContent = (i + 1) + ". " + x.q;
      const p = document.createElement("p"); p.textContent = x.a.replace(/&#8217;/g, "’");
      d.append(s, p); host.appendChild(d);
    });
  });
}
