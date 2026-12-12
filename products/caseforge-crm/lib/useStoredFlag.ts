import { useCallback, useEffect, useState } from "react";

export function useStoredFlag(key: string): [boolean, (next: boolean) => void] {
  const [on, setOn] = useState(false);
  useEffect(() => {
    try {
      setOn(window.localStorage.getItem(key) === "1");
    } catch {

    }
  }, [key]);
  const set = useCallback(
    (next: boolean) => {
      setOn(next);
      try {
        window.localStorage.setItem(key, next ? "1" : "0");
      } catch {

      }
    },
    [key],
  );
  return [on, set];
}
