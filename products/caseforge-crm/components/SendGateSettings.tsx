"use client";

import { useCallback, useEffect, useState } from "react";
import { loadAppSettings } from "@/lib/appSettings";
import { auditLine, loadSafelist, previewHref, saveSafelist, stateNote, toggled, type SafelistView } from "@/lib/sendGateSafelist";

export function SafelistList({ view, canEdit, error, onToggle }: { view: SafelistView; canEdit: boolean; error: string; onToggle: (key: string) => void }) {
  const [shown, setShown] = useState<{ key: string; label: string } | null>(null);
  return (
    <div className="sgs-split">
    <div className="sgs">
      <p className="sgs-intro">
        Tick the emails the send gate may send by itself, after its fifteen-minute countdown. Every other email stays a draft for a person to send. Unticking
        takes effect at once; a new tick reaches the gate with its next deploy.
      </p>
      {!canEdit && <p className="sgs-note">Only an administrator can change these; you can read them here.</p>}
      <ul className="sgs-list" aria-label="Automatic emails">
        {view.items.map((item) => {
          const note = stateNote(item);
          return (
            <li key={item.key} className="sgs-row">
              <label className="sgs-label" title={item.tip}>
                <input type="checkbox" checked={item.ticked} disabled={!canEdit} onChange={() => onToggle(item.key)} aria-describedby={`sgs-tip-${item.key}`} />
                <span className="sgs-name">{item.label}</span>
                <span className="sgs-help" aria-hidden="true">?</span>
              </label>
              <span id={`sgs-tip-${item.key}`} className="sgs-tip">{item.tip}</span>
              {note && <span className="sgs-state" data-state={item.state}>{note}</span>}
              <button type="button" className="cf-btn cf-btn--neutral sgs-preview-button" aria-pressed={shown?.key === item.key} aria-label={`Preview: ${item.label}`} onClick={() => setShown({ key: item.key, label: item.label })}>
                Preview
              </button>
            </li>
          );
        })}
      </ul>
      {error && (
        <p className="sgs-error" role="alert">
          {error}
        </p>
      )}
      <section aria-labelledby="sgs-recent">
        <h3 id="sgs-recent" className="sgs-title">
          Recent changes
        </h3>
        {view.audit.length === 0 ? (
          <p className="sgs-note">No changes yet.</p>
        ) : (
          <ul className="sgs-audit">
            {view.audit.map((row, index) => (
              <li key={index}>{auditLine(row)}</li>
            ))}
          </ul>
        )}
      </section>
    </div>
    <section className="sgs-pane" aria-label="Email preview">
      <h3 className="sgs-title">{shown ? shown.label : "Preview"}</h3>
      {shown ? (

        <iframe key={shown.key} title={`The email: ${shown.label}`} src={previewHref(shown.key)} sandbox="allow-popups allow-popups-to-escape-sandbox" />
      ) : (
        <p className="sgs-note">Press Preview beside an email to see it as it goes out now.</p>
      )}
    </section>
    </div>
  );
}

export function SendGateSettings() {
  const [view, setView] = useState<SafelistView | null>(null);
  const [canEdit, setCanEdit] = useState(false);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let cancelled = false;
    void Promise.all([loadSafelist(), loadAppSettings()]).then(([list, app]) => {
      if (cancelled) return;
      if (list.state === "ok") setView(list.view);
      else setFailed(true);
      setCanEdit(app.state === "ok" && app.view.can_edit);
    });
    return () => {
      cancelled = true;
    };
  }, []);
  const toggle = useCallback(
    async (key: string) => {
      if (busy || !view) return;
      setBusy(true);
      const result = await saveSafelist(toggled(view, key));
      setBusy(false);
      setError(result.ok ? "" : result.message);
      if (result.ok) setView(result.view);
    },
    [busy, view],
  );
  if (failed && !view) return <p role="alert">The safelist could not be loaded. Try again shortly.</p>;
  if (!view) return <p>Loading the safelist</p>;
  return <SafelistList view={view} canEdit={canEdit} error={error} onToggle={(key) => void toggle(key)} />;
}
