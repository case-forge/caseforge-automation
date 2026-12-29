"use client";

import { useEffect, useState } from "react";
import { londonTodayIso } from "./hearings";

type Host = Pick<Document, "addEventListener" | "removeEventListener">;

export function watchLondonDay(onDay: (today: string) => void, host: Host = document): () => void {
  const look = () => onDay(londonTodayIso());
  const timer = setInterval(look, 60_000);
  host.addEventListener("visibilitychange", look);
  return () => {
    clearInterval(timer);
    host.removeEventListener("visibilitychange", look);
  };
}

export function useLondonToday(): string {
  const [today, setToday] = useState(() => londonTodayIso());
  useEffect(() => watchLondonDay(setToday), []);
  return today;
}
