import { PageTopBar } from "./PageTopBar";
import type { ReactNode } from "react";

export function FirmPage({ children, wide = false }: { children: ReactNode; wide?: boolean }) {
  return (
    <main className={wide ? "page-shell page-shell--wide firm-page" : "page-shell firm-page"}>
      <PageTopBar />
      {children}
    </main>
  );
}
