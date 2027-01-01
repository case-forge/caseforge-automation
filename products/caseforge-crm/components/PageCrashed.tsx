"use client";

import { useEffect } from "react";
import { RESCUE_URL } from "@/lib/firmLinks";

export function PageCrashed({ error, retry }: { error: Error & { digest?: string }; retry: () => void }) {
  useEffect(() => {
    reportError(error);
  }, [error]);
  return (
    <>
      <h1>This page hit a problem</h1>
      <p>Anything you had already saved is safe. Try the page again first.</p>
      <p>If other pages are broken too, open the rescue page. It shows what is working, and an administrator can restart the CRM there.</p>
      <p className="page-crashed-actions">
        <button type="button" className="cf-btn cf-btn--primary" onClick={retry}>
          Try again
        </button>
        <a className="cf-btn cf-btn--secondary" href={RESCUE_URL}>
          Open the rescue page
        </a>
      </p>
      {error.digest && <p className="page-crashed-code">Error code {error.digest}</p>}
    </>
  );
}
