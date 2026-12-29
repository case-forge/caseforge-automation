"use client";

import { useEffect, useRef, useState } from "react";
import { completeTodo, createTodo, fetchTodoClients, useTodos } from "@/lib/todos";
import type { Todo, TodoClient } from "@/lib/todos";
import { matchingTodos } from "@/lib/todoSort";
import type { OpenClientTarget } from "@/lib/robotNotices";
import { ActorKindLabel } from "./ActorKindLabel";
import { IconClose, IconSearch } from "./icons";

type OpenClient = (name: string, target?: OpenClientTarget) => void;

function Row({ todo, onToggle, busy, onOpenClient }: { todo: Todo; onToggle: () => void; busy: boolean; onOpenClient?: OpenClient }) {
  const client = todo.client_name ?? "";
  return (
    <tr data-done={todo.is_done}>
      <td className="todo-table-tick">
        <input type="checkbox" checked={todo.is_done} disabled={busy} onChange={onToggle} aria-label={`${todo.is_done ? "Reopen" : "Done"}: ${todo.title}`} />
      </td>
      <td className="todo-table-entry" title={todo.notes || undefined}>
        {todo.title}
      </td>
      <td>
        {client && onOpenClient ? (
          <button type="button" className="cf-btn cf-btn--link" onClick={() => onOpenClient(client, { matterId: String(todo.matter_id) })}>
            {client}
          </button>
        ) : (
          client
        )}
      </td>
      <td>
        <ActorKindLabel kind={todo.made_by_kind} />
      </td>
      <td>
        <ActorKindLabel kind={todo.closed_by_kind} />
      </td>
    </tr>
  );
}

export function TodoBoard({ onOpenClient }: { onOpenClient?: OpenClient }) {
  const { items, loading, error } = useTodos({ view: "board" });
  const [text, setText] = useState("");
  const [busyId, setBusyId] = useState("");
  const [adding, setAdding] = useState(false);
  const [failed, setFailed] = useState("");
  const typed = text.trim();
  const rows = matchingTodos(items, typed);
  const input = useRef<HTMLInputElement>(null);
  const [found, setFound] = useState<{ text: string; clients: TodoClient[] }>({ text: "", clients: [] });

  const [chosen, setChosen] = useState<number | null>(null);
  const clients = typed ? found.clients : [];
  const pick = (from: TodoClient[]) => (chosen === null ? (from.length === 1 ? from[0] : undefined) : from.find((c) => c.matter_id === chosen));
  const attached = pick(clients);
  const ghost = typed !== "" && !loading && (rows.length === 0 || clients.length > 0);

  useEffect(() => {
    if (!typed) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void fetchTodoClients(typed, controller.signal).then((list) => {
        if (!controller.signal.aborted) setFound({ text: typed, clients: list });
      });
    }, 250);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [typed]);

  function change(value: string) {
    setText(value);
    if (!value.trim()) {
      setChosen(null);
      setFound({ text: "", clients: [] });
    }
  }

  async function run(work: () => Promise<unknown>) {
    setFailed("");
    try {
      await work();
    } catch (err) {
      setFailed(err instanceof Error ? err.message : "Could not save that.");
    }
  }

  async function add() {
    if (!typed || adding) return;
    setAdding(true);
    await run(async () => {

      const named = found.text === typed ? found.clients : await fetchTodoClients(typed);
      await createTodo({ title: typed, matterId: pick(named)?.matter_id });
      change("");
    });
    setAdding(false);
  }

  return (
    <div className="todo-board">
      <form
        className="todo-bar"
        onSubmit={(e) => {
          e.preventDefault();
          void add();
        }}
      >
        {text ? (
          <button
            type="button"
            className="cf-btn cf-btn--icon cf-btn--compact search-lead-clear"
            aria-label="Clear the search"
            title="Clear the search"
            onClick={() => {
              change("");
              input.current?.focus();
            }}
          >
            <IconClose aria-hidden="true" />
          </button>
        ) : (
          <span className="todo-bar-glass">
            <IconSearch aria-hidden="true" />
          </span>
        )}
        <input ref={input} type="search" placeholder="Search, or type a new note" aria-label="Search, or type a new note" maxLength={300} value={text} onChange={(e) => change(e.target.value)} />
        <button type="submit" className="cf-btn cf-btn--primary" disabled={!typed || adding}>
          {adding ? "Adding…" : "Add note"}
        </button>
      </form>
      {clients.length > 0 && (
        <div className="todo-bar-clients" role="group" aria-label="Client for this note">
          <span>Client:</span>
          {clients.map((c) => (
            <button
              key={c.matter_id}
              type="button"
              className="cf-btn"
              aria-pressed={attached?.matter_id === c.matter_id}
              onClick={() => setChosen(attached?.matter_id === c.matter_id ? 0 : c.matter_id)}
            >
              {c.client_name}
            </button>
          ))}
        </div>
      )}
      {(error || failed) && (
        <p className="assign-notice assign-notice--error" role="alert">
          {failed || error}
        </p>
      )}
      <div className="todo-table-wrap">
        <table className="todo-table">
          <thead>
            <tr>
              <th scope="col">Done</th>
              <th scope="col">Entry</th>
              <th scope="col">Client</th>
              <th scope="col">Made by</th>
              <th scope="col">Closed by</th>
            </tr>
          </thead>
          <tbody>
            {ghost && (
              <tr className="todo-table-ghost" aria-label="How the note will look">
                <td className="todo-table-tick">
                  <input type="checkbox" disabled aria-hidden="true" />
                </td>
                <td className="todo-table-entry">{typed}</td>
                <td>{attached?.client_name}</td>
                <td>
                  <ActorKindLabel kind="person" />
                </td>
                <td />
              </tr>
            )}
            {rows.map((todo) => (
              <Row
                key={todo.todo_id}
                todo={todo}
                busy={busyId === todo.todo_id}
                onOpenClient={onOpenClient}
                onToggle={() => {
                  setBusyId(todo.todo_id);
                  void run(() => completeTodo(todo.todo_id, !todo.is_done)).then(() => setBusyId(""));
                }}
              />
            ))}
          </tbody>
        </table>
        {rows.length === 0 && !ghost && <p className="assign-empty">{loading ? "Reading the list…" : "Nothing on the list."}</p>}
      </div>
    </div>
  );
}
