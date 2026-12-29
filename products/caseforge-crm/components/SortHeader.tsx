"use client";

import type { SortState } from "@/lib/sortRows";

export function SortArrow({ dir, inline = true }: { dir: "asc" | "desc" | null; inline?: boolean }) {
  if (!dir) return null;
  return <span className="sort-header-arrow" aria-hidden="true">{inline ? "\u00A0" : ""}{dir === "asc" ? "\u25B2" : "\u25BC"}</span>;
}

export function SortHeader<K extends string>({
  label,
  sortKey,
  sort,
  onSort,
  className,
}: {
  label: string;
  sortKey: K;
  sort: SortState<K> | null;
  onSort: (key: K) => void;
  className?: string;
}) {
  const active = sort?.key === sortKey ? sort.dir : null;
  return (
    <button
      type="button"
      className={`sort-header${className ? ` ${className}` : ""}`}
      aria-label={`Sort by ${label}${active ? `, currently ${active === "asc" ? "ascending" : "descending"}` : ""}`}
      data-sort={active ?? undefined}
      onClick={() => onSort(sortKey)}
    >
      <span>{label}</span>
      <SortArrow dir={active} inline={false} />
    </button>
  );
}
