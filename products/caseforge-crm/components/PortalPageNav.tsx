"use client";

import { useRef, useState } from "react";
import { useDismiss } from "@/lib/dismiss";
import { stepKey } from "@/lib/portalPages";

export interface PortalNavItem {
  key: string;
  title: string;
  entered?: boolean;
}

export function PortalPageNav({
  items,
  current,
  onGo,
}: {
  items: PortalNavItem[];
  current: string;
  onGo: (key: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const keys = items.map((i) => i.key);
  const at = keys.indexOf(current);
  const back = stepKey(keys, current, -1);
  const next = stepKey(keys, current, 1);

  useDismiss(open, () => setOpen(false), box);

  const here = items[at];
  return (
    <>
      <nav className="ptl-sidelist" aria-label="Portal pages">
        {items.map((item, i) => (
          <button
            key={item.key}
            type="button"
            className="ptl-page-link"
            aria-current={item.key === current ? "page" : undefined}
            onClick={() => onGo(item.key)}
          >
            <span className="ptl-pagenum">{i + 1}</span>
            <span className="ptl-pagename">{item.title}</span>
            {item.entered ? <span className="ptl-entered">entered</span> : null}
          </button>
        ))}
      </nav>
      <div className="ptl-pagebar" ref={box}>
        <button
          type="button"
          className="cf-btn cf-btn--neutral"
          disabled={!back}
          onClick={() => back && onGo(back)}
          aria-label="Previous page"
        >
          ‹ Back
        </button>
        <div className="ptl-pagepick">
          <button
            type="button"
            className="cf-btn cf-btn--neutral ptl-pagetitle"
            aria-haspopup="listbox"
            aria-expanded={open}
            onClick={() => setOpen((o) => !o)}
          >
            <span className="ptl-pagenum">
              {at >= 0 ? `${at + 1} of ${items.length}` : ""}
            </span>
            <span className="ptl-pagename">{here?.title ?? "Pages"}</span>
            <span aria-hidden="true">▾</span>
          </button>
          {open ? (
            <ol
              className="ptl-pagelist"
              role="listbox"
              aria-label="Portal pages"
            >
              {items.map((item, i) => (
                <li
                  key={item.key}
                  role="option"
                  aria-selected={item.key === current}
                >
                  <button
                    type="button"
                    className="ptl-page-link"
                    aria-current={item.key === current ? "page" : undefined}
                    onClick={() => {
                      setOpen(false);
                      onGo(item.key);
                    }}
                  >
                    <span className="ptl-pagenum">{i + 1}</span>
                    <span className="ptl-pagename">{item.title}</span>
                    {item.entered ? (
                      <span className="ptl-entered">entered</span>
                    ) : null}
                  </button>
                </li>
              ))}
            </ol>
          ) : null}
        </div>
        <button
          type="button"
          className="cf-btn cf-btn--neutral"
          disabled={!next}
          onClick={() => next && onGo(next)}
          aria-label="Next page"
        >
          Next ›
        </button>
      </div>
    </>
  );
}

export function PortalPageFoot({
  keys,
  current,
  onGo,
  top = false,
}: {
  top?: boolean;
  keys: string[];
  current: string;
  onGo: (key: string) => void;
}) {
  const back = stepKey(keys, current, -1);
  const next = stepKey(keys, current, 1);
  return (
    <div className={top ? "ptl-pagefoot ptl-pagehead" : "ptl-pagefoot"}>
      <button
        type="button"
        className="cf-btn cf-btn--neutral"
        disabled={!back}
        onClick={() => back && onGo(back)}
      >
        ‹ Back
      </button>
      <button
        type="button"
        className="cf-btn cf-btn--neutral"
        disabled={!next}
        onClick={() => next && onGo(next)}
      >
        Next ›
      </button>
    </div>
  );
}
