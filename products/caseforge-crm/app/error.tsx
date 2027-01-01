"use client";

import { FirmPage } from "@/components/FirmPage";
import { PageCrashed } from "@/components/PageCrashed";

export default function PageError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <FirmPage>
      <PageCrashed error={error} retry={reset} />
    </FirmPage>
  );
}
