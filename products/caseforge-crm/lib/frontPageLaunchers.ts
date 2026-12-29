
import type { ComponentType, SVGProps } from "react";
import { IconCalendar, IconFunnel } from "@/components/icons";
import type { CornerId } from "./cornerPrompts";

export interface Launcher {
  id: string;
  label: string;
  icon: ComponentType<SVGProps<SVGSVGElement>>;
  window: CornerId;

  hint: string;
}

export const LAUNCHERS: Launcher[] = [
  { id: "hearings", label: "Hearings Panel", icon: IconCalendar, window: "hearings", hint: "Open the hearings panel" },
  { id: "classifier", label: "Improve Classifier", icon: IconFunnel, window: "classifier", hint: "Open the email classifier question" },
];

export function visibleLaunchers(hidden: readonly string[], list: Launcher[] = LAUNCHERS): Launcher[] {
  return list.filter((l) => !hidden.includes(l.id));
}
