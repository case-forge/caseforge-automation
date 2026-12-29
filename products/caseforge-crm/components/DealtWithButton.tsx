"use client";

import { useState } from "react";
import { markDealtWith } from "@/lib/opsHealth";

export function DealtWithButton({ id, onDone }: { id: string; onDone: () => void }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function confirm() {
    setBusy(true);
    setError("");
    try {
      await markDealtWith(id);
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : "It could not be saved.");
      setBusy(false);
    }
  }

  if (!asking) {
    return (
      <div className="dealt-with">
        <button type="button" className="cf-btn cf-btn--secondary cf-btn--small" onClick={() => setAsking(true)}>
          Dealt with
        </button>
      </div>
    );
  }
  return (
    <div className="dealt-with" role="group" aria-label="Confirm this alert is dealt with">
      <p className="dealt-with-question">Has the signed statement reached the court by post or through the portal? This clears the alert for everyone and records your name.</p>
      <button type="button" className="cf-btn cf-btn--primary cf-btn--small" disabled={busy} onClick={() => void confirm()}>
        {busy ? "Saving..." : "Yes, dealt with"}
      </button>
      <button type="button" className="cf-btn cf-btn--secondary cf-btn--small" disabled={busy} onClick={() => setAsking(false)}>
        Cancel
      </button>
      {error && (
        <p className="dealt-with-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
