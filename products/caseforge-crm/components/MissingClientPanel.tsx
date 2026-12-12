"use client";

import { useEffect, useState } from "react";

export type MissedReferral = {
  message_id: string;
  name: string;
  subject: string;
  received: string;
  has_attachments: boolean;
  logged_as: string;
  on_file: { matter_id: string; name: string }[];
};

export type MissedResult = { message_id: string; name: string; status: string; matter_id: string | number | null; made: boolean; message: string };

export function receivedLabel(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "Europe/London" });
}

export function loggedAsLabel(logged: string): string {
  switch (logged) {
    case "never read":
      return "The intake never read this email.";
    case "thin-referral":
      return "The intake read it as having no client details.";
    case "extract-failed":
    case "name-extract-failed":
    case "pdf-extract-failed":
      return "The intake could not read it.";
    case "insert-failed":
      return "The intake could not save the client.";
    default:
      return "";
  }
}

export function MissedReferralRow({
  item, checked, onToggle,
}: { item: MissedReferral; checked: boolean; onToggle: () => void }) {
  const note = loggedAsLabel(item.logged_as);
  return (
    <li className="missing-client-row">
      <label className="new-client-check">
        <input type="checkbox" checked={checked} onChange={onToggle} />
        <span>
          <strong>{item.name}</strong> <span className="new-client-note">referred {receivedLabel(item.received)}</span>
          {note && <span className="new-client-note missing-client-sub">{note}</span>}
          {item.on_file.length > 0 && (
            <span className="missing-client-warn">
              Already on file: {item.on_file.map((c) => `${c.name} (matter ${c.matter_id})`).join(", ")}. Only tick this if it is a different person.
            </span>
          )}
        </span>
      </label>
    </li>
  );
}

type Scanned = { referrals: MissedReferral[]; error: "" } | { referrals: null; error: string };

async function scanReferrals(name: string): Promise<Scanned> {
  try {
    const res = await fetch("/api/new-client/missed/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) return { referrals: null, error: String(body.error ?? body.detail ?? "The search could not be done. Nothing was made.") };
    return { referrals: (body.referrals ?? []) as MissedReferral[], error: "" };
  } catch {
    return { referrals: null, error: "The search could not be done. Nothing was made." };
  }
}

export function MissingClientPanel({ onBack, onDone }: { onBack: () => void; onDone: () => void }) {
  const [phase, setPhase] = useState<"scanning" | "list" | "creating" | "done">("scanning");
  const [items, setItems] = useState<MissedReferral[]>([]);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [searchOpen, setSearchOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [searchedFor, setSearchedFor] = useState("");
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState("");
  const [results, setResults] = useState<MissedResult[]>([]);

  useEffect(() => {
    let cancelled = false;
    void scanReferrals("").then((got) => {
      if (cancelled) return;
      if (got.referrals) setItems(got.referrals);
      else setError(got.error);
      setPhase("list");
    });
    return () => {
      cancelled = true;
    };
  }, []);

  async function search() {
    const name = typed.trim();
    if (!name || searching) return;
    setSearching(true);
    setError("");
    const got = await scanReferrals(name);
    setSearching(false);
    if (!got.referrals) {
      setError(got.error);
      return;
    }
    setSearchedFor(name);

    setItems(got.referrals);
    setPicked(new Set());
  }

  function toggle(id: string) {
    setPicked((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function create() {
    if (picked.size === 0 || phase === "creating") return;
    setPhase("creating");
    setError("");
    try {
      const res = await fetch("/api/new-client/missed/create", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message_ids: [...picked] }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(String(body.error ?? body.detail ?? "The clients could not be added. Search again to see what is still missing."));
        setPhase("list");
        return;
      }
      setResults((body.results ?? []) as MissedResult[]);
      setPhase("done");
    } catch {
      setError("The clients were not finished. Search again to see what is still missing.");
      setPhase("list");
    }
  }

  if (phase === "done") {
    return (
      <div className="new-client-done">
        <ul className="missing-client-list">
          {results.map((r) => (
            <li key={r.message_id}>
              <strong>{r.name || "Referral"}</strong>: {r.message}
              {r.made && r.matter_id ? ` (matter ${r.matter_id})` : ""}
            </li>
          ))}
        </ul>
        <div className="new-client-actions">
          <button type="button" className="cf-btn cf-btn--primary" onClick={onDone}>Done</button>
        </div>
      </div>
    );
  }

  const scanning = phase === "scanning";
  return (
    <div className="missing-client">
      {scanning ? (
        <p className="new-client-note" aria-live="polite">Looking through referrer referrals…</p>
      ) : items.length > 0 ? (
        <>
          <p className="new-client-note">
            {searchedFor ? `Referrals close to “${searchedFor}”:` : "These referrals did not become clients. Tick the ones that are missing."}
          </p>
          <ul className="missing-client-list">
            {items.map((item) => (
              <MissedReferralRow key={item.message_id} item={item} checked={picked.has(item.message_id)} onToggle={() => toggle(item.message_id)} />
            ))}
          </ul>
        </>
      ) : (
        <p className="new-client-note" aria-live="polite">
          {searchedFor ? `No referrer referral found close to “${searchedFor}”.` : "Every recent referral is already a client."}
        </p>
      )}
      {!scanning && (
        <div className="missing-client-find">
          {searchOpen ? (
            <form
              onSubmit={(event) => {
                event.preventDefault();
                void search();
              }}
            >
              <label>
                Client&apos;s name
                <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" maxLength={120} autoFocus />
              </label>
              <button type="submit" className="cf-btn" disabled={!typed.trim() || searching}>{searching ? "Searching…" : "Search"}</button>
            </form>
          ) : (
            <button type="button" className="cf-btn cf-btn--link" onClick={() => setSearchOpen(true)}>Can&apos;t see them?</button>
          )}
        </div>
      )}
      {error && <p className="new-client-error" role="alert">{error}</p>}
      <div className="new-client-actions new-client-actions--split">
        <button type="button" className="cf-btn cf-btn--flush dialog-button--quiet" onClick={onBack}>Back</button>
        <button type="button" className="cf-btn cf-btn--primary" disabled={picked.size === 0 || phase === "creating"} onClick={() => void create()}>
          {phase === "creating" ? "Adding…" : picked.size > 1 ? `Add ${picked.size} clients` : "Add client"}
        </button>
      </div>
    </div>
  );
}
