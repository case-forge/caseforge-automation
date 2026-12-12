import { PILL_TIPS, type PillFlag } from "@/lib/types";

export function StatusFlagPill({ flag, className }: { flag: PillFlag; className: string }) {
  if (!flag.href) {
    return (
      <span className={className} title={PILL_TIPS[flag.name]} data-flag={flag.name}>
        {flag.label}
      </span>
    );
  }
  return (
    <a
      className={`${className} status-flag-link`}
      data-flag={flag.name}
      href={flag.href}
      target="_blank"
      rel="noopener noreferrer"
      title={PILL_TIPS[flag.name]}
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => e.stopPropagation()}
    >
      {flag.label}
    </a>
  );
}
