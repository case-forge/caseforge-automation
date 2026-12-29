"use client";

import { useEffect, useRef, useState } from "react";
import { useDismiss } from "@/lib/dismiss";
import { HeaderOverflowEntry } from "./HeaderOverflow";
import type { SVGProps } from "react";
import { fetchTodoSummary, TODOS_CHANGED_EVENT } from "@/lib/todos";
import type { TodoSummary } from "@/lib/todos";
import { TodoBoard } from "./TodoBoard";
import { startVisiblePoll } from "@/lib/visiblePoll";

export function IconTick(props: SVGProps<SVGSVGElement>) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2.2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" {...props}>
      <path d="M4.5 12.5l4.8 4.8L19.5 7" />
    </svg>
  );
}

export function badgeLabel(attention: number): string {
  return attention > 0 ? `Tasks, ${attention} need attention` : "Tasks";
}

function useSummary(): TodoSummary {
  const [summary, setSummary] = useState<TodoSummary>({});
  useEffect(() => {
    let cancelled = false;
    const load = () => void fetchTodoSummary().then((s) => !cancelled && setSummary(s)).catch(() => {});
    const stopPoll = startVisiblePoll(load, 120_000);
    window.addEventListener(TODOS_CHANGED_EVENT, load);
    return () => {
      cancelled = true;
      stopPoll();
      window.removeEventListener(TODOS_CHANGED_EVENT, load);
    };
  }, []);
  return summary;
}

export function TodoHeader({ onOpenClient }: { onOpenClient?: (name: string) => void }) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const summary = useSummary();
  const attention = summary.attention ?? 0;

  const entryRef = useRef<HTMLButtonElement>(null);
  useDismiss(open, () => setOpen(false), rootRef, entryRef);

  return (
    <div className="attention" ref={rootRef}>
      <button
        type="button"
        className="cf-btn cf-btn--flush attention-button attention-button--todo"
        data-header-measure=""
        data-active={attention > 0}
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-label={badgeLabel(attention)}
        title="Tasks"
        onClick={() => setOpen((v) => !v)}
      >
        <IconTick />
        {attention > 0 && (
          <span className="attention-count" aria-hidden="true">
            {attention}
          </span>
        )}
      </button>
      <HeaderOverflowEntry
        ref={entryRef}
        icon={<IconTick />}
        label="Tasks"
        ariaLabel={badgeLabel(attention)}
        count={attention}
        tone="attention-button--todo"
        active={attention > 0}
        expanded={open}
        onClick={() => setOpen((v) => !v)}
      />
      {open && (
        <div className="attention-panel todo-panel" role="dialog" aria-label="To Do">
          <TodoBoard
            onOpenClient={
              onOpenClient
                ? (n) => {
                    setOpen(false);
                    onOpenClient(n);
                  }
                : undefined
            }
          />
        </div>
      )}
    </div>
  );
}
