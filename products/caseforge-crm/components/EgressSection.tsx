"use client";

import { dateTimeLabel, egressFlagLine, egressState, type SystemEgress } from "@/lib/systemStatus";

export function EgressSection({ egress }: { egress: SystemEgress | undefined }) {
  const state = egressState(egress);
  return (
    <section aria-label="Egress watch">
      <h2 className="system-health-heading">Egress watch</h2>
      <p className="system-health-muted">Where the production box sends data: it learns the usual places and flags a new one that takes a large upload.</p>
      {egress?.flags.map((flag) => (
        <p key={`${flag.dst}-${flag.at}`} className="egress-flag" role="alert">
          Large upload to a new place: {egressFlagLine(flag)}, {dateTimeLabel(flag.at) || "time unknown"}
        </p>
      ))}
      <div className={`system-provider system-provider--${state.tone}`}>
        <div className="system-provider-row">
          <span className="system-provider-name">Watcher</span>
          <span className={`system-provider-state system-provider-state--${state.tone}`}>{state.label}</span>
        </div>
        <p className="system-provider-detail">{state.why}</p>
        {egress?.available && (
          <p className="system-provider-checked">
            last pass {dateTimeLabel(egress.last_pass) || "unknown"} · {egress.known_destinations} known destinations ·{" "}
            {egress.learning ? "still learning" : "learning finished"}
            {egress.flags.length === 0 ? " · no large upload flagged on record" : ""}
          </p>
        )}
      </div>
      {egress?.available &&
        (egress.recent.length === 0 ? (
          <p className="system-health-muted">No new destinations on record.</p>
        ) : (
          <table className="egress-table">
            <caption className="models-sr">Recent new destinations, newest first</caption>
            <thead>
              <tr>
                <th scope="col">First seen</th>
                <th scope="col">New destination</th>
                <th scope="col">Ports</th>
              </tr>
            </thead>
            <tbody>
              {egress.recent.map((e) => (
                <tr key={`${e.dst}-${e.at}`}>
                  <td>
                    {dateTimeLabel(e.at) || "unknown"}
                    {e.learning ? " (while learning)" : ""}
                  </td>
                  <td>{e.dst}</td>
                  <td>{e.ports.join(", ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ))}
    </section>
  );
}
