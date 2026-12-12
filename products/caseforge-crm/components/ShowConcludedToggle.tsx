"use client";

export function ShowConcludedToggle({
  show,
  onChange,
  hidden,
}: {
  show: boolean;
  onChange: (next: boolean) => void;

  hidden: number;
}) {
  return (
    <label className="show-concluded">
      <input type="checkbox" checked={show} onChange={(event) => onChange(event.target.checked)} />
      <span>Show concluded{!show && hidden > 0 ? ` (${hidden} hidden)` : ""}</span>
    </label>
  );
}
