"use client";

import { useEffect, useState } from "react";
import { readChoices, visibleFrontColumns, type FrontChoices } from "@/lib/statusBoardFrontColumns";
import { BoardConfirm } from "./BoardConfirm";
import { NudgeCell } from "./NudgeCell";
import { WETRANSFER_HELP } from "@/lib/boardHelp";
import { clientHref } from "@/lib/clientLink";
import { nudgeDocFor } from "@/lib/nudge";
import { PortalCell } from "./PortalCell";
import { showsPortal } from "@/lib/portalCell";
import type { StatusBoardItem } from "@/lib/matterMilestones";
import { boardDate } from "@/lib/matterMilestones";
import { boardLinkFor } from "@/lib/boardLinks";
import { BoardDateLink } from "./BoardDateLink";
import { refreshStatusBoardRows } from "@/lib/statusBoardRows";
import { wetransferGiven, wetransferInFlight } from "@/lib/wetransferBanner";
import {
  COMPACT_COLUMNS,
  daysWaiting,
  formatBoardDay,
  isNewReferral,
  nextCompactSort,
  sortCompact,
  waitingLabel,
  type CompactSort,
} from "@/lib/boardCompact";
import { SortArrow } from "./SortHeader";

export function WaitingTag({ days }: { days: number | null }) {
  return days === null ? null : <span className="sb-waiting-tag">{waitingLabel(days)}</span>;
}

function WetransferGate({
  matterId,
  onChanged,
}: {
  matterId: string;
  onChanged?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  function close() {
    if (busy) return;
    setOpen(false);
    setError("");
  }

  async function yes() {
    if (busy) return;

    if (wetransferGiven.has(matterId) || wetransferInFlight.has(matterId)) {
      setOpen(false);
      onChanged?.();
      return;
    }
    setBusy(true);
    setError("");
    wetransferInFlight.add(matterId);
    try {
      const res = await fetch("/api/wetransfer-gate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ matter_id: matterId }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(String(body.error ?? "The permission could not be recorded."));
        return;
      }
      wetransferGiven.add(matterId);
      setOpen(false);
      onChanged?.();
      void refreshStatusBoardRows();
    } catch {
      setError("The permission could not be recorded.");
    } finally {
      wetransferInFlight.delete(matterId);
      setBusy(false);
    }
  }

  return (
    <>
      <button
        type="button"
        className="sb-wetransfer"
        aria-haspopup="dialog"
        aria-label="Download permission needed"
        title={WETRANSFER_HELP}
        onClick={() => setOpen(true)}
      >
        Permission
      </button>
      {open && (
        <BoardConfirm
          titleId={`wetransfer-title-${matterId}`}
          title="Do you grant permission to download the documents?"
          error={error}
          busy={busy}
          onYes={yes}
          onNo={close}
        />
      )}
    </>
  );
}

const SB_DATE_MIN_REM = 6;
const SB_NO_REM = 4.5;

function clientColumnCh(items: readonly StatusBoardItem[]): number {
  const longest = items.reduce((m, i) => Math.max(m, i.client_name.length + 6), 0);
  return Math.min(32, Math.max(14, Math.ceil(longest * 1.05) + 1));
}

export function StatusBoardTable({
  items,
  now,
  onChanged,
}: {
  items: readonly StatusBoardItem[];
  now?: Date;
  onChanged?: () => void;
}) {

  const [choices, setChoices] = useState<FrontChoices>({});
  useEffect(() => setChoices(readChoices()), []);
  const columns = visibleFrontColumns(COMPACT_COLUMNS, choices);

  const clientCh = clientColumnCh(items);

  const [sort, setSort] = useState<CompactSort>(null);
  const rows = sortCompact(items, sort, COMPACT_COLUMNS);
  const heading = (by: string, label: string) => (
    <th key={by} scope="col" aria-sort={sort?.by === by ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}>
      <button type="button" className="status-board-sort" onClick={() => setSort(nextCompactSort(sort, by))}>
        {label}
        <SortArrow dir={sort?.by === by ? sort.dir : null} />
      </button>
    </th>
  );
  const minRem = (choices.no ? SB_NO_REM : 0) + columns.length * SB_DATE_MIN_REM;
  return (
    <div className="sb-compact-scroll">
      <table className="sb-compact-table" style={{ minWidth: `calc(${clientCh}ch + ${minRem}rem)` }}>
        <colgroup>
          <col style={{ width: `${clientCh}ch` }} />
          {choices.no && <col style={{ width: `${SB_NO_REM}rem` }} />}
          {columns.map((c) => (
            <col key={c.key} />
          ))}
        </colgroup>
        <thead>
          <tr>
            {heading("client", "Client")}
            {choices.no && heading("no", "No.")}
            {columns.map((c) => heading(c.key, c.label))}
          </tr>
        </thead>
        <tbody>
          {rows.map((item) => (
            <tr key={item.matter_id} className={item.dropped_out ? "sb-dropped" : undefined}>
              <th scope="row" title={item.dropped_out ? "Dropped out" : undefined}>
                <a className="sb-client-link" href={clientHref(item.client_name, { matterId: item.matter_id })}>{item.client_name}</a>
                {isNewReferral(item, now) && (
                  <span className="sb-compact-tag">New</span>
                )}
                <WaitingTag days={daysWaiting(item, now)} />
              </th>
              {choices.no && <td className="sb-compact-no">{item.matter_id}</td>}
              {columns.map((c) => {
                const iso = c.value(item);
                const label = formatBoardDay(iso);
                const nudgeDoc = nudgeDocFor(item, c.key, iso);
                if (nudgeDoc) {
                  return <NudgeCell key={c.key} matterId={item.matter_id} clientName={item.client_name} doc={nudgeDoc} phone={item.phone} className="sb-compact-empty" onChanged={onChanged} />;
                }
                if (showsPortal(item, c.key, iso)) {
                  return <PortalCell key={c.key} className="sb-compact-empty" />;
                }
                if (c.key === "contacted" && item.wetransfer_pending) {
                  return (
                    <td key={c.key} className="sb-compact-empty">
                      <WetransferGate
                        matterId={item.matter_id}
                        onChanged={onChanged}
                      />
                    </td>
                  );
                }
                return label ? (
                  <td
                    key={c.key}
                    className="sb-compact-done"
                    title={boardDate(iso)}
                    aria-label={boardDate(iso)}
                  >
                    <BoardDateLink href={boardLinkFor(item, c.key)} columnKey={c.key}>
                      {label}
                    </BoardDateLink>
                  </td>
                ) : (
                  <td
                    key={c.key}
                    className="sb-compact-empty"
                    aria-label="Not yet"
                  >
                    –
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
