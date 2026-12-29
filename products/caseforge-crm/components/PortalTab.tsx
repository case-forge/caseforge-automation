"use client";

import { useEffect, useMemo, useState, type CSSProperties } from "react";
import { PortalPageFoot, PortalPageNav } from "./PortalPageNav";
import { ResizeHandle, usePaneWidth } from "./ResizeHandle";
import { backgroundFetch } from "@/lib/loadingBar";
import { C100_TASK_STATUS, TASK_PAGE_KEYS, caseDashed, caseDigits, chooseStart, copyText } from "@/lib/portalPages";
import type { PortalPosition } from "@/lib/portalPages";
import type { PortalField, PortalPage, PortalPages, PortalRoute } from "@/lib/portalPages";

const TASKS_KEY = "__tasks";

function useCopied(): [string, (id: string, text: string) => void] {
  const [done, setDone] = useState("");
  return [
    done,
    (id, text) => {
      void copyText(text).then((ok) => {
        setDone(ok ? id : `${id}!`);
        window.setTimeout(() => setDone(""), 1600);
      });
    },
  ];
}

function CopyButton({ id, text, done, onCopy, what }: { id: string; text: string; done: string; onCopy: (id: string, text: string) => void; what: string }) {
  const state = done === id ? "Copied" : done === `${id}!` ? "Press Ctrl+C" : "Copy";
  return (
    <button type="button" className="cf-btn cf-btn--chip ptl-copy" data-copied={done === id ? "yes" : undefined} aria-label={`Copy ${what}`} onClick={() => onCopy(id, text)}>
      {state}
    </button>
  );
}

function Missing({ note }: { note?: string }) {
  return <span className="ptl-missing">{note || "Not in the record."}</span>;
}

function routeLabel(r: { id: string; title: string }): string {
  return r.id === "c100" ? "C100" : r.id === "fl401" ? "FL401" : r.title;
}

const FOLDABLE_LABEL = /^(Previous name|Address Line|County)/i;
function isEmptyOptional(f: PortalField): boolean {
  return (f.kind === "text" || f.kind === "textarea") && !!f.optional && !f.value && FOLDABLE_LABEL.test(f.label);
}

function Field({ field, id, done, onCopy }: { field: PortalField; id: string; done: string; onCopy: (id: string, text: string) => void }) {
  const star = "optional" in field && field.optional ? "" : "*";
  const label = <span className="ptl-label">{star}{field.label}</span>;
  const note = field.note && field.kind !== "text" && field.kind !== "textarea" ? <span className="ptl-note">{field.note}</span> : null;
  switch (field.kind) {
    case "text":
    case "textarea": {
      const hasNote = field.note ? <span className="ptl-note">{field.note}</span> : null;
      return (
        <div className="ptl-field">
          {label}
          {hasNote}
          {field.link ? <a className="ptl-note" href={field.link} target="_blank" rel="noopener noreferrer">Open the signed witness statement</a> : null}
          <div className="ptl-row">
            {field.kind === "textarea" ? (
              <textarea className="ptl-input ptl-area" readOnly value={field.value} rows={Math.min(6, Math.max(2, Math.ceil(field.value.length / 70)))} />
            ) : (
              <input className="ptl-input" readOnly value={field.value} aria-label={field.label} />
            )}
            {field.copy ? <CopyButton id={id} text={field.value} done={done} onCopy={onCopy} what={field.label} /> : !field.value && !field.optional ? <Missing /> : null}
          </div>
        </div>
      );
    }
    case "date": {
      const { day, month, year } = field.parts;
      const parts: [string, string][] = [["Day", day], ["Month", month], ["Year", year]];
      return (
        <div className="ptl-field">
          {label}
          {note}
          <div className="ptl-row ptl-date">
            {parts.map(([name, value]) => (
              <span key={name} className="ptl-date-part">
                <span className="ptl-date-name">{name}</span>
                <input className="ptl-input ptl-date-box" readOnly value={value} aria-label={`${field.label}: ${name}`} />
                {value ? <CopyButton id={`${id}-${name}`} text={value} done={done} onCopy={onCopy} what={`${field.label}, ${name.toLowerCase()}`} /> : null}
              </span>
            ))}
            {!day && !month && !year ? <Missing /> : null}
          </div>
        </div>
      );
    }
    case "select":
      return (
        <div className="ptl-field">
          {label}
          {note}
          <div className="ptl-row">
            <select className="ptl-input ptl-select" value={field.value} onChange={() => undefined} aria-label={field.label}>
              <option value="">-- Select a value --</option>
              {field.value && !field.options.includes(field.value) ? <option value={field.value}>{field.value}</option> : null}
              {field.options.map((o) => (
                <option key={o} value={o}>{o}</option>
              ))}
            </select>
            {field.copy ? <CopyButton id={id} text={field.value} done={done} onCopy={onCopy} what={field.label} /> : <Missing />}
          </div>
        </div>
      );
    case "radio":
      return (
        <fieldset className="ptl-field ptl-choices">
          <legend>{label}</legend>
          {note}
          {field.options.map((o) => (
            <label key={o} className="ptl-choice">
              <input type="radio" name={id} checked={field.value === o} onChange={() => undefined} />
              <span>{o}</span>
            </label>
          ))}
          {!field.value ? <Missing note={field.note ? "Not answered here." : undefined} /> : null}
        </fieldset>
      );
    case "checkbox":
      return (
        <fieldset className="ptl-field ptl-choices">
          <legend>{label}</legend>
          {note}
          {field.options.map((o) => (
            <label key={o} className="ptl-choice">
              <input type="checkbox" checked={field.values.includes(o)} onChange={() => undefined} />
              <span>{o}</span>
            </label>
          ))}
        </fieldset>
      );
  }
}

function TaskList({ route, onOpen, pages }: { route: PortalRoute; onOpen: (key: string) => void; pages: PortalPage[] }) {
  const keys = new Set(pages.map((p) => p.key));
  return (
    <div className="ptl-tasks">
      {(route.tasks ?? []).map((group) => (
        <section key={group.group} className="ptl-task-group">
          <h3>{group.group}</h3>
          <ul>
            {group.items.map((item) => {
              const key = TASK_PAGE_KEYS[item];
              const status = C100_TASK_STATUS[item] ?? "Not started";
              return (
                <li key={item}>
                  {key && keys.has(key) ? (
                    <button type="button" className="cf-btn cf-btn--link" onClick={() => onOpen(key)}>{item}</button>
                  ) : (
                    <span>{item}</span>
                  )}
                  {status ? <span className="ptl-status">{status}</span> : null}
                </li>
              );
            })}
          </ul>
        </section>
      ))}
      <p className="ptl-note">Statuses are the portal&apos;s own, as seen on 8 December. The pages with a link are laid out here; the rest are not yet.</p>
    </div>
  );
}

export function PortalTab({ matterId }: { matterId: string }) {
  const [data, setData] = useState<PortalPages | null>(null);
  const [error, setError] = useState("");
  const [routeId, setRouteId] = useState<string>("");
  const [pageKey, setPageKey] = useState<string>("");

  const [cases, setCases] = useState<Record<string, string>>({});
  const [caseNote, setCaseNote] = useState<Record<string, string>>({});
  const [done, onCopy] = useCopied();

  const [listWidth, setListWidth] = usePaneWidth("caseforge-client-viewer:portal-list-width", 240, 140, 480);

  const browserCase = (id: string, onlyApplication: boolean): string => {
    try {
      return window.localStorage.getItem(`portal-case-${matterId}-${id}`) ?? (onlyApplication ? window.localStorage.getItem(`portal-case-${matterId}`) ?? "" : "");
    } catch {
      return "";
    }
  };

  const saveCase = async (id: string, value: string) => {
    setCaseNote((n) => ({ ...n, [id]: "Saving…" }));
    try {
      const res = await fetch("/api/portal-case-numbers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ matter_id: matterId, route: id, case_number: value.trim() }),
      });
      if (res.ok) {
        setCaseNote((n) => ({ ...n, [id]: value.trim() ? "Saved" : "" }));
        return;
      }
      const body = (await res.json().catch(() => ({}))) as { detail?: unknown; error?: unknown };
      setCaseNote((n) => ({ ...n, [id]: `Not saved: ${typeof body.detail === "string" ? body.detail : typeof body.error === "string" ? body.error : "try again"}` }));
    } catch {
      setCaseNote((n) => ({ ...n, [id]: "Not saved: could not reach the server" }));
    }
  };

  const loadCases = async (body: PortalPages, keep: Record<string, string>, moveUp: boolean, get: typeof fetch = fetch): Promise<Record<string, string>> => {
    let server: Record<string, string> = {};
    try {
      const res = await get(`/api/portal-case-numbers?matter_id=${encodeURIComponent(matterId)}`, { cache: "no-store" });
      if (res.ok) server = ((await res.json()) as { numbers?: Record<string, string> }).numbers ?? {};
    } catch {

    }
    const next: Record<string, string> = { ...keep };
    for (const r of body.routes) {
      if (next[r.id]) continue;
      const held = server[r.id] ?? "";
      const local = held ? "" : browserCase(r.id, body.routes.length === 1);
      next[r.id] = held || local;
      if (moveUp && !held && caseDigits(local)) void saveCase(r.id, local);
    }
    return next;
  };

  useEffect(() => {
    let live = true;
    setData(null);
    setError("");
    fetch(`/api/portal-pages?matter_id=${encodeURIComponent(matterId)}`, { cache: "no-store" })
      .then(async (res) => (res.ok ? ((await res.json()) as PortalPages) : Promise.reject(new Error("bad"))))
      .then((body) => {
        if (!live) return;
        let saved: PortalPosition | null = null;
        try {
          saved = JSON.parse(window.localStorage.getItem(`portal-pos-${matterId}`) ?? "null") as PortalPosition | null;
        } catch {
          saved = null;
        }
        const start = chooseStart(body.routes, saved, TASKS_KEY);
        setData(body);
        setRouteId(start.routeId);
        setPageKey(start.pageKey);
        void loadCases(body, {}, true).then((next) => live && setCases(next));
      })
      .catch(() => live && setError("The portal pages could not be loaded."));
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [matterId]);

  useEffect(() => {
    if (!data || !routeId || !pageKey) return;
    try {
      window.localStorage.setItem(`portal-pos-${matterId}`, JSON.stringify({ routeId, pageKey }));
    } catch {

    }
  }, [data, matterId, routeId, pageKey]);

  useEffect(() => {
    if (!data) return;
    let live = true;
    const refresh = () => {
      if (document.visibilityState !== "visible") return;

      backgroundFetch(`/api/portal-pages?matter_id=${encodeURIComponent(matterId)}`, { cache: "no-store" })
        .then(async (res) => (res.ok ? ((await res.json()) as PortalPages) : Promise.reject(new Error("bad"))))
        .then((body) => {
          if (!live) return;
          setData((old) => (old && JSON.stringify(old.routes) === JSON.stringify(body.routes) && old.orders.join() === body.orders.join() ? old : body));
          void loadCases(body, {}, false, backgroundFetch).then((next) => live && setCases((old) => ({ ...next, ...Object.fromEntries(Object.entries(old).filter(([, v]) => v)) })));
        })
        .catch(() => undefined);
    };
    const timer = window.setInterval(refresh, 60_000);
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      live = false;
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data !== null, matterId]);

  const route = useMemo(() => data?.routes.find((r) => r.id === routeId) ?? data?.routes[0], [data, routeId]);
  const caseText = cases[route?.id ?? ""] ?? "";
  const digits = caseDigits(caseText);
  const shown = digits ? caseDashed(digits) : caseText.trim();

  if (error) return <p className="ptl-empty" role="alert">{error}</p>;
  if (!data) return <p className="ptl-empty">Loading the portal pages…</p>;
  if (!route) return <p className="ptl-empty">This matter has no C100 or FL401 application recorded, so there are no portal pages to show.</p>;

  const pages = route.pages;
  const onTasks = pageKey === TASKS_KEY && !!route.tasks;
  const page = onTasks ? undefined : pages.find((p) => p.key === pageKey) ?? pages[0];

  return (
    <div className="ptl">
      <header className="ptl-head">
        <div className="cf2-bar">
          <h2 className="cf2-title">Portal</h2>
        </div>
        {data.contains_c8 ? <p className="ptl-c8" role="note">This client has a C8: the contact details here are the real ones. Mark them confidential in the portal.</p> : null}
        <div className="ptl-casebar">
        {data.routes.length > 1 ? (
          <div className="cf-segment ptl-switch" role="group" aria-label="Application">
            {data.routes.map((r) => (
              <button
                key={r.id}
                type="button"
                className="cf-btn cf-btn--segment"
                aria-pressed={r.id === route.id}
                onClick={() => {
                  setRouteId(r.id);
                  setPageKey(r.tasks ? TASKS_KEY : r.pages[0]?.key ?? "");
                }}
              >
                {routeLabel(r)}
              </button>
            ))}
          </div>
        ) : null}
        <label className="ptl-casebox">
          <span>Portal case number</span>
          <input
            className="ptl-input"
            value={caseText}
            placeholder="Paste the 16-digit case number"
            onChange={(e) => {
              const value = e.target.value;
              setCases((prev) => ({ ...prev, [route.id]: value }));

              if (caseDigits(value) || value.trim() === "") void saveCase(route.id, value);
              else setCaseNote((n) => ({ ...n, [route.id]: "" }));
            }}
          />
          {digits ? <CopyButton id="case" text={caseDashed(digits)} done={done} onCopy={onCopy} what="the case number" /> : null}
          {caseNote[route.id] ? <span className="ptl-note" role="status">{caseNote[route.id]}</span> : null}
        </label>
        </div>
      </header>

      <div className="ptl-body" style={{ "--ptl-list": `${listWidth}px` } as CSSProperties}>
        <PortalPageNav
          items={[...(route.tasks ? [{ key: TASKS_KEY, title: "Case tasks" }] : []), ...pages.map((p) => ({ key: p.key, title: p.title, entered: p.entered }))]}
          current={onTasks ? TASKS_KEY : page?.key ?? ""}
          onGo={setPageKey}
        />

        <div className="ptl-resize">
          <ResizeHandle width={listWidth} onResize={setListWidth} min={140} max={480} label="Resize the page list and the page" />
        </div>

        <section className="ptl-card" aria-label={onTasks ? "Case tasks" : page?.title}>
          <PortalPageFoot
            top
            keys={[...(route.tasks ? [TASKS_KEY] : []), ...pages.map((p) => p.key)]}
            current={onTasks ? TASKS_KEY : page?.key ?? ""}
            onGo={setPageKey}
          />
          <p className="ptl-brand">MyHMCTS · Manage Cases</p>
          <h3 className="ptl-title">{onTasks ? "Case tasks" : page?.title}</h3>
          {shown ? <p className="ptl-case">Casenumber: {shown}</p> : <p className="ptl-case ptl-missing">Casenumber: paste it above.</p>}
          {onTasks ? (
            <TaskList route={route} pages={pages} onOpen={setPageKey} />
          ) : page ? (
            <>
              {page.entered ? <p className="ptl-note">Answers as already entered in the portal for this case (8 December).</p> : null}
              {page.intro ? <p className="ptl-note">{page.intro}</p> : null}
              {page.fields.map((f, i) => (isEmptyOptional(f) ? null : <Field key={`${page.key}-${i}`} field={f} id={`${page.key}-${i}`} done={done} onCopy={onCopy} />))}
              {page.fields.some(isEmptyOptional) ? (
                <details className="ptl-quiet">
                  <summary>
                    {page.fields.filter(isEmptyOptional).length} optional {page.fields.filter(isEmptyOptional).length === 1 ? "box" : "boxes"} with nothing recorded
                  </summary>
                  <ul>
                    {page.fields.filter(isEmptyOptional).map((f, i) => (
                      <li key={i}>{f.label}</li>
                    ))}
                  </ul>
                </details>
              ) : null}
            </>
          ) : null}
          <PortalPageFoot
            keys={[...(route.tasks ? [TASKS_KEY] : []), ...pages.map((p) => p.key)]}
            current={onTasks ? TASKS_KEY : page?.key ?? ""}
            onGo={setPageKey}
          />
        </section>
      </div>
    </div>
  );
}
