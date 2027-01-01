import type { ReactNode } from "react";
import { DemoSpotlight } from "@/components/DemoSpotlight";
import { MinimisedTabs } from "@/components/MinimisedTabs";

export default function Template({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <MinimisedTabs />
      <DemoSpotlight />
    </>
  );
}
