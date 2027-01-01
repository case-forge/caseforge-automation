"use client";

import { PageCrashed } from "@/components/PageCrashed";
import "./globals.css";
import "./buttons.css";
import "./firmpage.css";

export default function GlobalError({ error }: { error: Error & { digest?: string } }) {
  return (
    <html lang="en-GB">
      <body>
        <title>This page hit a problem</title>
        <main className="page-shell firm-page">
          <PageCrashed error={error} retry={() => window.location.reload()} />
        </main>
      </body>
    </html>
  );
}
