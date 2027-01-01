"use client";

import { useCallback, useEffect, useState } from "react";
import { closingLetterDate } from "./accreditationTypes";
import type { Accreditation, AccreditationKind, AccreditationMakeOptions, AccreditationMakeResult } from "./accreditationTypes";

async function readError(res: Response, fallback: string): Promise<never> {
  const body = await res.json().catch(() => ({}));
  throw new Error(typeof body?.error === "string" && body.error ? body.error : fallback);
}

export async function fetchAccreditation(matterId: string, { advice = true }: { advice?: boolean } = {}): Promise<Accreditation> {
  const extra = advice ? "" : "&advice=false";
  const res = await fetch(`/api/lexcel?matter_id=${encodeURIComponent(matterId)}${extra}`, { cache: "no-store" });
  if (!res.ok) return readError(res, "Could not load the Lexcel letters.");
  return res.json();
}

export function useClosingLetterDate(matterId: string): string {
  const [text, setText] = useState("");
  useEffect(() => {
    let cancelled = false;
    setText("");
    fetchAccreditation(matterId, { advice: false })
      .then((l) => {
        if (!cancelled) setText(closingLetterDate(l));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [matterId]);
  return text;
}

export async function makeAccreditationLetter(matterId: string, kind: AccreditationKind, variant?: string, options: AccreditationMakeOptions = {}): Promise<AccreditationMakeResult> {
  const res = await fetch("/api/lexcel/make", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      matter_id: matterId,
      kind,
      ...(variant ? { variant } : {}),
      ...(options.letterDate ? { letter_date: options.letterDate } : {}),
    }),
  });
  if (!res.ok) return readError(res, "The letter was not made.");
  return res.json();
}

export async function setAccreditationAuto(matterId: string, resume = false): Promise<{ ok: boolean; message: string }> {
  const res = await fetch("/api/lexcel/auto", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ matter_id: matterId, resume }),
  });
  if (!res.ok) return readError(res, "That did not go through.");
  return res.json();
}

export function useAccreditation(matterId: string): { data: Accreditation | null; error: string; setData: (l: Accreditation) => void; refresh: () => void } {
  const [data, setData] = useState<Accreditation | null>(null);
  const [error, setError] = useState("");
  const [nonce, setNonce] = useState(0);
  const refresh = useCallback(() => setNonce((n) => n + 1), []);

  useEffect(() => {
    let cancelled = false;
    fetchAccreditation(matterId)
      .then((l) => {
        if (!cancelled) {
          setData(l);
          setError("");
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Could not load the Lexcel letters.");
      });
    return () => {
      cancelled = true;
    };
  }, [matterId, nonce]);

  return { data, error, setData, refresh };
}
