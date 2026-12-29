"use client";

import { useEffect, useMemo, useState } from "react";
import { HEARING_COLUMNS, chosenHearing, hearingCell, hearingDay, hearingRows } from "@/lib/boardHearings";
import type { HearingSort, HearingsResponse } from "@/lib/boardHearings";
import { clientHref } from "@/lib/clientLink";
import { SortArrow } from "./SortHeader";

export function BoardHearings({ needle, reload, onBusy }: { needle: string; reload: number; onBusy: (busy: boolean) => void }) {
  const [board, setBoard] = useState<HearingsResponse | null>(null);
  const [failed, setFailed] = useState(false);
  const [chosen, setChosen] = useState<Record<string, number>>({});
  const [sort, setSort] = useState<HearingSort>({ by: "hearing", dir: "asc" });

  useEffect(() => {
    let cancelled = false;
    onBusy(true);
    fetch("/api/status-board/hearings", { cache: "no-store" })
      .then((res) => {
        if (!res.ok) throw new Error("hearings");
        return res.json() as Promise<HearingsResponse>;
      })
      .then((body) => {
        if (cancelled) return;
        setBoard({ items: Array.isArray(body.items) ? body.items : [], in_review: Number(body.in_review) || 0 });
        setFailed(false);
      })
      .catch(() => !cancelled && setFailed(true))
      .finally(() => !cancelled && onBusy(false));
    return () => {
      cancelled = true;
    };
  }, [reload, onBusy]);

  const all = useMemo(() => hearingRows(board?.items ?? [], sort), [board, sort]);
  const rows = all.filter((r) => !needle || r.client_name.toLowerCase().includes(needle) || r.matter_id.includes(needle));
  const heading = (by: HearingSort["by"], label: string) => (
    <th scope="col" aria-sort={sort.by === by ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}>
      <button type="button" className="status-board-sort" onClick={() => setSort({ by, dir: sort.by === by && sort.dir === "asc" ? "desc" : "asc" })}>
        {label}
        <SortArrow dir={sort.by === by ? sort.dir : null} />
      </button>
    </th>
  );

  if (!board) return failed ? <p className="status-board-error" role="alert">The hearings could not be loaded.</p> : <p role="status">Loading…</p>;
  const waiting = board.in_review ?? 0;
  return (
    <>
      <div className="status-board-count-row">
        <p className="status-board-count" role="status">
          {rows.length} of {all.length} {all.length === 1 ? "client" : "clients"} with an upcoming hearing.
          {waiting > 0 && ` ${waiting} ${waiting === 1 ? "hearing is" : "hearings are"} waiting for review in the Hearings Panel and not shown.`}
        </p>
      </div>
      {failed && <p className="status-board-error" role="alert">The hearings could not be reloaded.</p>}
      <div className="status-board-scroll">
        <table className="status-board-table status-board-table--hearings">
          <colgroup>
            <col className="status-board-col-client" />
            <col className="status-board-col-hearing" />
            <col className="status-board-col-type" />
            {HEARING_COLUMNS.map((c) => (
              <col key={c.key} className="status-board-col-date" />
            ))}
          </colgroup>
          <thead>
            <tr>
              {heading("client", "Client")}
              {heading("hearing", "Hearing")}
              <th scope="col">Type</th>
              {HEARING_COLUMNS.map((c) => (
                <th key={c.key} scope="col" title={c.title}>
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const hearing = chosenHearing(row, chosen[row.matter_id]);
              return (
                <tr key={row.matter_id}>
                  <th scope="row" title={row.client_name}>
                    <a className="sb-client-link" href={clientHref(row.client_name, { matterId: row.matter_id })} target="_blank" rel="noopener noreferrer">{row.client_name}</a>
                  </th>
                  <td title={[hearing.hearing_time.slice(0, 5), hearing.court].filter(Boolean).join(", ")}>
                    {row.hearings.length > 1 ? (
                      <select
                        className="status-board-hearing-select"
                        aria-label={`Hearing shown for ${row.client_name}`}
                        value={hearing.hearing_id}
                        onChange={(e) => setChosen({ ...chosen, [row.matter_id]: Number(e.target.value) })}
                      >
                        {row.hearings.map((h, i) => (
                          <option key={h.hearing_id} value={h.hearing_id}>
                            {i + 1} · {hearingDay(h.hearing_date)}
                          </option>
                        ))}
                      </select>
                    ) : (
                      hearingDay(hearing.hearing_date)
                    )}
                  </td>
                  <td title={hearing.hearing_type}>
                    {hearing.notice === "without notice" && <span className="hearing-badge hearing-badge--exparte">Ex parte</span>}{" "}
                    {hearing.hearing_type || <span className="status-board-empty">–</span>}
                  </td>
                  {HEARING_COLUMNS.map((c) => {
                    const words = hearingCell(hearing.milestones[c.key]);
                    return words ? (
                      <td key={c.key} className="status-board-done">{words}</td>
                    ) : (
                      <td key={c.key} className="status-board-empty" aria-label="Not yet">–</td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
        {rows.length === 0 && (
          <p className="status-board-empty-state" role="status">
            {needle ? "No client with an upcoming hearing matches." : "No upcoming hearings."}
          </p>
        )}
      </div>
    </>
  );
}
