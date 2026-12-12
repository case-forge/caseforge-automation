"use client";

import { Fragment } from "react";
import { SCRIPT, withVat } from "@/lib/switchboard";
import { BoxButtons, boxProps, type BoxControls } from "./SwitchboardBox";

function groups() {
  const out: { name: string; rows: { label: string; value: string; note?: string }[] }[] = [];
  const group = (name: string) => {
    let g = out.find((x) => x.name === name);
    if (!g) { g = { name, rows: [] }; out.push(g); }
    return g;
  };
  for (const p of SCRIPT.prices) group(p.group).rows.push({ label: p.label, value: withVat(p.price), note: p.note });
  group("Other services").rows.push(...SCRIPT.services.map((v) => ({ label: v.label, value: v.answer, note: v.note })));
  return out;
}

const GROUPS = groups();

export function SwitchboardPrices({ controls }: { controls: BoxControls }) {
  return (
    <aside {...boxProps("switchboard-prices-box", controls)} aria-label="Private work prices">
      <header className="switchboard-prices-head" {...controls.drag}>
        <strong>Prices</strong>
        <BoxButtons name="prices" controls={controls} />
      </header>
      <div className="switchboard-prices-body" hidden={controls.state.folded}>
        {GROUPS.map((g) => (
          <details key={g.name} className="switchboard-prices-group" open>
            <summary>{g.name}</summary>
            {g.name === SCRIPT.stampAndSign.group && (
              <div className="switchboard-stamp">
                <p>{SCRIPT.stampAndSign.about}</p>
                <table className="switchboard-prices">
                  <tbody>
                    {SCRIPT.stampAndSign.pages.map((p) => (
                      <tr key={p.label}><th scope="row">{p.label}</th><td>{p.price}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <table className="switchboard-prices">
              <tbody>
                {g.rows.map((r) => (
                  <Fragment key={r.label}>
                    <tr>
                      <th scope="row">{r.label}</th>
                      <td>{r.value}</td>
                    </tr>
                    {r.note && (
                      <tr><td colSpan={2} className="switchboard-prices-note">{r.note}</td></tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </details>
        ))}
      </div>
    </aside>
  );
}
