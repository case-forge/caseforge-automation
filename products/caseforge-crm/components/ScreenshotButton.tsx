"use client";

import { useEffect, useRef, useState } from "react";
import { useDevMode } from "@/lib/devMode";
import { captureDetails, capturePage, countScreenshot, keepMenusOpen, pageErrors, useScreenshotCount, watchPageErrors } from "@/lib/screenshot";
import { BoardConfirm } from "./BoardConfirm";
import { IconCamera, IconCheck } from "./icons";

const SAVED_MARK_MS = 2500;

const MAX_DATA_URL_LENGTH = Math.floor((7 * 1024 * 1024 * 4) / 3);

type Shot = { screen: string; details: ReturnType<typeof captureDetails>; errors: string[]; whole: Promise<string> | null };

function List({ shot, whole, note }: { shot: Shot; whole: boolean; note: string }) {
  const { details, errors } = shot;
  const rows: [string, string][] = [
    ["Picture", whole ? "The whole page, from the top" : "What is on screen"],
    ["Page", details.page],
    ["Tab title", details.title],
    ["Theme", details.theme],
    ["Window size", `${details.width} x ${details.height}`],
    ["Browser", details.browser],
    ["Page errors", errors.length === 0 ? "None" : `${errors.length}: ${errors.join(" | ")}`],
    ["Your note", note.trim() || "None"],
    ["Added by the server", "Who you are, and the time"],
  ];
  return (
    <dl className="screenshot-sent" aria-label="What is saved with the picture">
      {rows.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function ScreenshotButton({ where = "header" }: { where?: "header" | "page" }) {
  const dev = useDevMode();
  const count = useScreenshotCount();
  const button = useRef<HTMLButtonElement>(null);
  const [taking, setTaking] = useState(false);
  const [shot, setShot] = useState<Shot | null>(null);
  const [whole, setWhole] = useState(false);
  const [wholeImage, setWholeImage] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const [failed, setFailed] = useState(false);
  const takeRef = useRef<() => void>(() => undefined);

  useEffect(() => (dev ? watchPageErrors() : undefined), [dev]);

  useEffect(() => {
    if (!saved) return;
    const timer = setTimeout(() => setSaved(false), SAVED_MARK_MS);
    return () => clearTimeout(timer);
  }, [saved]);

  useEffect(() => (button.current ? keepMenusOpen(button.current) : undefined), [dev]);

  useEffect(() => {
    if (!dev || where !== "header") return;
    const onKey = (event: KeyboardEvent) => {
      if (event.altKey && event.shiftKey && event.code === "KeyS") {
        event.preventDefault();
        takeRef.current();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [dev, where]);

  async function take() {
    if (taking) return;
    setTaking(true);
    setFailed(false);
    setSaved(false);
    try {
      const details = captureDetails();
      const errors = pageErrors();

      const wholePage = capturePage(true);
      wholePage.catch(() => undefined);
      const screen = await capturePage(false);
      setNote("");
      setError("");
      setWhole(false);
      setWholeImage(null);
      setShot({ screen, details, errors, whole: wholePage });
    } catch {
      setFailed(true);
    } finally {
      setTaking(false);
    }
  }
  takeRef.current = () => void take();

  async function chooseWhole(on: boolean) {
    setError("");
    setWhole(on);
    if (!on || !shot || wholeImage) return;
    try {
      setWholeImage(await shot.whole!);
    } catch {
      setWhole(false);
      setError("The whole page could not be drawn. Save what is on screen instead.");
    }
  }

  const picture = whole && wholeImage ? wholeImage : shot?.screen ?? "";

  async function save() {
    if (!shot || busy) return;
    if (whole && !wholeImage) return;
    if (picture.length > MAX_DATA_URL_LENGTH) {
      setError("The whole page is too big to keep. Untick it to save what is on screen.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const res = await fetch("/api/screenshots", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          page: shot.details.page,
          tab_title: shot.details.title,
          theme: shot.details.theme,
          browser: shot.details.browser,
          width: shot.details.width,
          height: shot.details.height,
          errors: shot.errors,
          note: note.trim(),
          image: picture.slice(picture.indexOf(",") + 1),
        }),
      });
      if (!res.ok) {
        const body = (await res.json().catch(() => null)) as { error?: unknown } | null;
        setError(typeof body?.error === "string" ? body.error : "The screenshot could not be saved.");
        return;
      }
      setShot(null);
      setSaved(true);
      countScreenshot();
    } catch {
      setError("The screenshot could not be saved.");
    } finally {
      setBusy(false);
    }
  }

  if (!dev) return null;

  const taken = count > 0 ? `, ${count} saved in this tab` : "";
  const label = saved ? `Screenshot saved${taken}` : failed ? "The screenshot could not be taken. Try again" : `Take a screenshot${taken}`;

  return (
    <div className={`screenshot-control screenshot-control--${where}`} {...(where === "header" ? { "data-header-fixed": "" } : {})}>
      <button ref={button} type="button" className="cf-btn cf-btn--flush header-view-button" aria-label={label} title={`${label} (Alt+Shift+S)`} aria-busy={taking} disabled={taking} data-failed={failed || undefined} onClick={() => void take()}>
        {saved ? <IconCheck aria-hidden="true" /> : <IconCamera aria-hidden="true" />}
        {count > 0 && (
          <span className="header-view-badge" aria-hidden="true">
            {count}
          </span>
        )}
      </button>
      <span className="sr-only" role="status">
        {saved || failed ? label : ""}
      </span>
      {shot && (
        <BoardConfirm titleId="screenshot-title" title="Save screenshot" error={error} busy={busy} yesDisabled={whole && !wholeImage} onYes={() => void save()} onNo={() => setShot(null)} className="screenshot-dialog" yesLabel="Save" noLabel="Cancel">
          <img className="screenshot-preview" src={picture} alt="The page as it will be saved" />
          <label className="screenshot-whole">
            <input type="checkbox" checked={whole} onChange={(event) => void chooseWhole(event.target.checked)} />
            {whole && !wholeImage ? "Drawing the whole page…" : "Whole page, scrolled parts included"}
          </label>
          <label className="screenshot-note">
            What is wrong? (optional)
            <textarea value={note} onChange={(event) => setNote(event.target.value)} maxLength={1000} rows={2} />
          </label>
          <List shot={shot} whole={whole} note={note} />
        </BoardConfirm>
      )}
    </div>
  );
}
