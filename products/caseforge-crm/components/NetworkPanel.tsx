"use client";

import { liveDownFromStatus } from "@/lib/outageMap";
import { dateTimeLabel, loadSystemStatus, providerStateLabel, clockLabel, type SystemProvider, type SystemStatusResponse } from "@/lib/systemStatus";
import { useCallback, useState } from "react";
import { FirmLinksPanel } from "./FirmLinksPanel";
import { OutageMap } from "./OutageMap";
import { Fold } from "./SystemStatusMore";
import { RefreshHead, useMinuteRead } from "./useMinuteRead";

function ProviderRow({ provider }: { provider: SystemProvider }) {
  const { label, tone } = providerStateLabel(provider);
  const checked = clockLabel(provider.checked_at);
  const detail = provider.title || provider.note;

  const showChecked = checked !== "" && (provider.state !== "unknown" || provider.note.startsWith("Could not check"));
  return (
    <li className={`system-provider system-provider--${tone}`}>
      <div className="system-provider-row">
        <span className="system-provider-name">{provider.name}</span>
        <span className={`system-provider-state system-provider-state--${tone}`}>{label}</span>
      </div>
      {detail && <p className="system-provider-detail">{detail}</p>}
      {showChecked && <p className="system-provider-checked">checked {checked}</p>}
    </li>
  );
}

function providersSummary(list: SystemProvider[]): string {
  const bad = list.filter((p) => p.state === "outage" || p.state === "degraded" || p.state === "maintenance").length;
  const unknown = list.filter((p) => p.state === "unknown").length;
  return `${list.length - bad - unknown} fine${bad ? `, ${bad} with a problem on their side` : ""}${unknown ? `, ${unknown} could not be checked` : ""}`;
}

function Connections({ status }: { status: SystemStatusResponse }) {
  const providers = status.providers.providers;
  const silent = status.functions.filter((f) => f.state !== "ok").length;
  return (
    <>
      <Fold title="Outside services" summary={providersSummary(providers)} open={providers.some((p) => p.state === "outage")}>
        <p className="system-health-muted">What each provider&rsquo;s own status page says. Grey means it could not be checked.</p>
        <ul className="system-health-list">
          {providers.map((p) => (
            <ProviderRow key={p.key} provider={p} />
          ))}
        </ul>
      </Fold>
      <Fold title="Azure Functions" summary={silent ? `${silent} with no data` : "last events on record"}>
        <ul className="system-health-list">
          {status.functions.map((f) => (
            <li key={f.key} className="system-provider">
              <div className="system-provider-row">
                <span className="system-provider-name">{f.name}</span>
                <span className="system-provider-state">{f.state === "ok" ? `last event ${dateTimeLabel(f.last_event)}` : "no data"}</span>
              </div>
            </li>
          ))}
        </ul>
      </Fold>
    </>
  );
}

export function NetworkPanel() {

  const [status, setStatus] = useState<SystemStatusResponse | null | undefined>(undefined);
  const read = useCallback(async (alive: () => boolean) => {
    const next = await loadSystemStatus();
    if (alive()) setStatus(next);
  }, []);
  const minute = useMinuteRead(read);
  const live = liveDownFromStatus(status ?? null);
  return (
    <div className="system-health">
      <RefreshHead {...minute} />
      <section aria-label="Links">
        <FirmLinksPanel />
      </section>
      {status === null && (
        <p className="system-health-stale" role="status">
          The live states could not be read just now, so the map below shows no real outage. It will try again in a minute.
        </p>
      )}
      {status && <Connections status={status} />}
      {status !== undefined && <OutageMap key={live.ids.join(",")} live={live} />}
    </div>
  );
}
