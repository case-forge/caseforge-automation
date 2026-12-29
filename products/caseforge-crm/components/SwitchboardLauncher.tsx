"use client";

import { IconCall } from "./icons";

export const SWITCHBOARD_EVENT = "switchboard:toggle";

export function SwitchboardLauncher() {
  return (
    <button type="button" className="cf-btn cf-btn--flush app-drawer-quick-list-item" onClick={() => window.dispatchEvent(new Event(SWITCHBOARD_EVENT))} data-menu-close="">
      <IconCall aria-hidden="true" />
      <span>Switchboard</span>
    </button>
  );
}
