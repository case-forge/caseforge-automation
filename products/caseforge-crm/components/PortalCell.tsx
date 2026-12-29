"use client";

import { PORTAL_TITLE } from "@/lib/portalCell";
import { PORTAL_URL } from "@/lib/types";

export function PortalCell({ className }: { className: string }) {
  return (
    <td className={`${className} sb-portal-cell`} title={PORTAL_TITLE}>
      <a className="sb-portal-link" href={PORTAL_URL} target="_blank" rel="noopener noreferrer">
        Portal
      </a>
    </td>
  );
}
