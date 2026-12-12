"use client";

import { useEffect, useState } from "react";
import { useModalFocus } from "@/lib/modalFocus";
import { DialogClose } from "./DialogClose";

interface CallFirst {
  name: string;
  phone: string;
  note: string;
  attendance: string;
}
interface CourtRoute {
  show: boolean;
  call_first: CallFirst | null;
  called: boolean;
  called_by: string;
}

export function CallFirstAlert({ matterId }: { matterId: string }) {
  const [route, setRoute] = useState<CourtRoute | null>(null);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let live = true;
    setRoute(null);
    fetch(`/api/court-route?matter_id=${encodeURIComponent(matterId)}`, { cache: "no-store" })
      .then(async (res) => (res.ok ? ((await res.json()) as CourtRoute) : Promise.reject(new Error("bad"))))
      .then((body) => live && setRoute(body))
      .catch(() => live && setRoute(null));
    return () => {
      live = false;
    };
  }, [matterId]);

  if (!route?.show || !route.call_first) return null;
  const { name, phone } = route.call_first;

  const called = route.called;

  function toggleCalled() {
    setBusy(true);
    setFailed(false);
    fetch("/api/court-route", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ matter_id: matterId, called: !called }),
    })
      .then(async (res) => (res.ok ? ((await res.json()) as CourtRoute) : Promise.reject(new Error("bad"))))
      .then((body) => setRoute(body))
      .catch(() => setFailed(true))
      .finally(() => setBusy(false));
  }

  return (
    <section className="portal-alert" role="status" aria-label="Call the court first">
      <span className="portal-alert-icon" aria-hidden="true">
        !
      </span>
      <p className="portal-alert-text">
        {name} wants a phone call before an application is sent. Call{" "}
        <a className="portal-alert-phone" href={`tel:${phone.replace(/\s+/g, "")}`}>
          {phone}
        </a>{" "}
        to book a hearing slot.{" "}
        <button type="button" className="cf-btn cf-btn--link portal-alert-list" aria-haspopup="dialog" onClick={() => setDetailsOpen(true)}>
          See details
        </button>
        .{" "}
        <button
          type="button"
          className={`cf-btn cf-btn--small portal-alert-open ${called ? "" : "cf-btn--primary"}`}
          aria-pressed={called}
          disabled={busy}
          title={called && route.called_by ? `Ticked by ${route.called_by}. Press to undo.` : undefined}
          onClick={toggleCalled}
        >
          {called ? `Called \u2713${route.called_by ? ` ${route.called_by}` : ""}` : "I have called"}
        </button>
        {failed && " It could not be saved. Try again."}
      </p>
      {detailsOpen && <CallFirstDetails call={route.call_first} onClose={() => setDetailsOpen(false)} />}
    </section>
  );
}

function CallFirstDetails({ call, onClose }: { call: CallFirst; onClose: () => void }) {
  const dialogRef = useModalFocus<HTMLDivElement>(true);
  return (
    <div className="new-client-backdrop" role="presentation" onClick={onClose}>
      <div
        ref={dialogRef}
        className="new-client-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="call-first-title"
        onClick={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") onClose();
        }}
      >
        <DialogClose onClose={onClose} />
        <h2 id="call-first-title">{call.name}: call first</h2>
        <p>
          Call{" "}
          <a href={`tel:${call.phone.replace(/\s+/g, "")}`}>{call.phone}</a> to book a hearing slot before sending the application.
        </p>
        {call.attendance && <p>{call.attendance}</p>}
        {call.note && <p>{call.note}</p>}
      </div>
    </div>
  );
}
