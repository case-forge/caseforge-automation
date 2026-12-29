"use client";

import { useAutoSendData } from "./autoSendStore";
import { applyFilter, defaultFilter } from "./statusBoardFilter";
import { autoSendBadge, wetransferBadge } from "./launcherBadges";
import type { Badge } from "./launcherBadges";
import { useStatusBoardRows } from "./statusBoardRows";

export interface LauncherBadges {
  "status-board": Badge | null;
  "auto-sent": Badge | null;
}

export function useLauncherBadges(): LauncherBadges {

  const autoSend = useAutoSendData();

  const rows = useStatusBoardRows();
  return {
    "status-board": rows ? wetransferBadge(applyFilter(rows, defaultFilter(rows).filter)) : null,
    "auto-sent": autoSend.status === "ready" ? autoSendBadge(autoSend.items) : null,
  };
}
