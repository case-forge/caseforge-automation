"use strict";

const toTop = document.createElement("button");
toTop.className = "cf-ascend";
toTop.type = "button";
toTop.title = "Return to top";
toTop.setAttribute("aria-label", "Return to top");
toTop.hidden = true;
toTop.append(document.createElement("i"));
toTop.firstChild.setAttribute("aria-hidden", "true");
document.body.append(toTop);
toTop.addEventListener("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));
const syncTop = () => { toTop.hidden = window.scrollY < 300; };
window.addEventListener("scroll", syncTop, { passive: true });
syncTop();
