"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useDevMode } from "@/lib/devMode";
import { captureDetails, capturePage, pageErrors, watchPageErrors } from "@/lib/screenshot";
import { withMarks, type Mark } from "@/lib/drawOnPicture";
import { loadOpenReports, markDone, type OpenReport } from "@/lib/bugReports";
import { BoardConfirm } from "./BoardConfirm";
import { DrawOnPicture } from "./DrawOnPicture";
import { BugReportSaid } from "./BugReportSaid";
import { IconBug } from "./icons";

const SENT_MARK_MS = 4000;

const MAX_DATA_URL_LENGTH = Math.floor((7 * 1024 * 1024 * 4) / 3);

type Kind = "bug" | "feature";
type Shot = { screen: string; details: ReturnType<typeof captureDetails>; errors: string[]; whole: Promise<string> };

const menuClosed = () => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done())));

function OpenReports() {
  const [items, setItems] = useState<OpenReport[] | null>(null);
  const [error, setError] = useState("");
  async function load() {
    if (items) return;
    const found = await loadOpenReports();
    if (found) setItems(found);
    else setError("The open reports could not be loaded.");
  }
  async function done(id: string) {
    setError("");
    if (await markDone(id)) setItems((now) => now?.filter((r) => r.report_id !== id) ?? null);
    else setError("That report could not be marked done.");
  }
  return (
    <details className="bug-open" onToggle={(event) => event.currentTarget.open && void load()}>
      <summary>Open reports</summary>
      {error && <p role="alert">{error}</p>}
      {items?.length === 0 && <p>None.</p>}
      <ul>
        {items?.map((r) => (
          <li key={r.report_id}>
            <span>
              <strong>{r.kind === "feature" ? "Feature" : "Bug"}</strong> {r.page} {r.created_utc.slice(0, 10)}, {r.reporter}
              <br />
              {r.note || "No note"}
            </span>
            <button type="button" className="cf-btn cf-btn--neutral" onClick={() => void done(r.report_id)}>
              Mark done
            </button>
          </li>
        ))}
      </ul>
    </details>
  );
}

export function BugReport({ where }: { where: "menu" | "page" }) {
  const dev = useDevMode();
  const [taking, setTaking] = useState(false);
  const busyTaking = useRef(false);
  const [shot, setShot] = useState<Shot | null>(null);
  const [whole, setWhole] = useState(false);
  const [wholeImage, setWholeImage] = useState<string | null>(null);
  const [marks, setMarks] = useState<Mark[]>([]);
  const [kind, setKind] = useState<Kind>("bug");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [said, setSaid] = useState("");

  useEffect(() => watchPageErrors(), []);

  useEffect(() => {
    if (!said) return;
    const timer = setTimeout(() => setSaid(""), SENT_MARK_MS);
    return () => clearTimeout(timer);
  }, [said]);

  const take = useCallback(async (first?: Promise<void>) => {
    if (busyTaking.current) return;
    busyTaking.current = true;
    setTaking(true);
    setSaid("");
    try {
      await first;
      const details = captureDetails();
      const errors = pageErrors();

      const wholePage = capturePage(true);
      wholePage.catch(() => undefined);
      const screen = await capturePage(false);
      setKind("bug");
      setNote("");
      setError("");
      setMarks([]);
      setWhole(false);
      setWholeImage(null);
      setShot({ screen, details, errors, whole: wholePage });
    } catch {
      setSaid("The picture could not be taken. Try again.");
    } finally {
      busyTaking.current = false;
      setTaking(false);
    }
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.altKey && event.shiftKey && event.code === "KeyS") {
        event.preventDefault();
        void take();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [take]);

  async function chooseWhole(on: boolean) {
    setError("");
    setMarks([]);
    setWhole(on);
    if (!on || !shot || wholeImage) return;
    try {
      setWholeImage(await shot.whole);
    } catch {
      setWhole(false);
      setError("The whole page could not be drawn. Send what is on screen instead.");
    }
  }

  const picture = whole && wholeImage ? wholeImage : (shot?.screen ?? "");

  async function send() {
    if (!shot || busy || (whole && !wholeImage)) return;
    setBusy(true);
    setError("");
    try {
      const image = await withMarks(picture, marks);
      if (image.length > MAX_DATA_URL_LENGTH) {
        setError("The whole page is too big to send. Untick it to send what is on screen.");
        return;
      }
      const { title, ...details } = shot.details;
      const res = await fetch("/api/bug-reports", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...details, tab_title: title, errors: shot.errors, kind, note: note.trim(), image: image.slice(image.indexOf(",") + 1) }),
      });
      if (!res.ok) {
        const body = (await res.json().catch(() => null)) as { error?: unknown } | null;
        setError(typeof body?.error === "string" ? body.error : "The report could not be sent.");
        return;
      }
      setShot(null);
      setSaid("Report sent. Thank you.");
    } catch {
      setError("The report could not be sent.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      {where === "menu" ? (
        <button type="button" className="cf-btn cf-btn--flush app-drawer-quick-list-item" data-menu-close="" aria-busy={taking} disabled={taking} onClick={() => void take(menuClosed())}>
          <IconBug aria-hidden="true" />
          <span>Bugs &amp; Features</span>
        </button>
      ) : (
        <button type="button" className="cf-btn cf-btn--flush header-view-button bug-page-button" aria-label="Report a bug or ask for a feature" title="Report a bug or ask for a feature (Alt+Shift+S)" aria-busy={taking} disabled={taking} onClick={() => void take()}>
          <IconBug aria-hidden="true" />
        </button>
      )}
      <BugReportSaid text={said} />
      {shot && (
        <BoardConfirm titleId="bug-report-title" title="Bugs & Features" error={error} busy={busy} yesDisabled={whole && !wholeImage} onYes={() => void send()} onNo={() => setShot(null)} className="bug-dialog" yesLabel="Send" noLabel="Cancel">
          <DrawOnPicture key={picture.length} picture={picture} marks={marks} onMarks={setMarks} />
          <label className="bug-whole">
            <input type="checkbox" checked={whole} onChange={(event) => void chooseWhole(event.target.checked)} />
            {whole && !wholeImage ? "Drawing the whole page…" : "Whole page, scrolled parts included"}
          </label>
          <fieldset className="bug-kind">
            <legend className="sr-only">What is this?</legend>
            {(["bug", "feature"] as const).map((id) => (
              <label key={id}>
                <input type="radio" name="bug-kind" checked={kind === id} onChange={() => setKind(id)} />
                {id === "bug" ? "Something is wrong" : "I would like something new"}
              </label>
            ))}
          </fieldset>
          <label className="bug-note">
            {kind === "bug" ? "What is wrong? (optional)" : "What would you like?"}
            <textarea value={note} onChange={(event) => setNote(event.target.value)} maxLength={1000} rows={2} />
          </label>
          <p className="bug-sent-with">Sent with your name, the time, the page you are on and your browser.</p>
          {dev && <OpenReports />}
        </BoardConfirm>
      )}
    </>
  );
}
