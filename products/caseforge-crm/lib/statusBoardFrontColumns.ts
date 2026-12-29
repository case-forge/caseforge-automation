import { BOARD_COLUMNS, type ColumnId } from "./statusBoardColumns";

export const FRONT_COLUMNS_KEY = "status-board-front-columns-v2";

export type FrontChoices = Partial<Record<ColumnId | "no", boolean>>;

const FRONT_TO_FULL: Readonly<Record<string, ColumnId>> = { referred: "joined" };

export const fullIdFor = (frontKey: string): ColumnId => FRONT_TO_FULL[frontKey] ?? (frontKey as ColumnId);

export const onFrontBoard = (id: ColumnId, frontKeys: readonly string[]): boolean => frontKeys.some((k) => fullIdFor(k) === id);

export function parseChoices(raw: string | null): FrontChoices {
  if (!raw) return {};
  try {
    const v: unknown = JSON.parse(raw);
    if (!v || typeof v !== "object" || Array.isArray(v)) return {};
    return Object.fromEntries(Object.entries(v).filter(([, on]) => typeof on === "boolean")) as FrontChoices;
  } catch {
    return {};
  }
}

export const serialiseChoices = (choices: FrontChoices): string => JSON.stringify(choices);

export const isShown = (choices: FrontChoices, id: ColumnId, frontKeys: readonly string[]): boolean => choices[id] ?? onFrontBoard(id, frontKeys);

export const setShown = (choices: FrontChoices, id: ColumnId | "no", shown: boolean): FrontChoices => ({ ...choices, [id]: shown });

export function visibleFrontColumns<T extends { key: string; label: string; value: BoardValue }>(compact: readonly T[], choices: FrontChoices): T[] {
  const frontKeys = compact.map((c) => c.key);
  return BOARD_COLUMNS.filter((c) => isShown(choices, c.id, frontKeys)).map(
    (c) => compact.find((f) => fullIdFor(f.key) === c.id) ?? ({ key: c.id, label: c.label, value: c.value } as T),
  );
}

type BoardValue = (item: Parameters<(typeof BOARD_COLUMNS)[number]["value"]>[0]) => string;

export function readChoices(): FrontChoices {
  try {
    return parseChoices(window.localStorage.getItem(FRONT_COLUMNS_KEY));
  } catch {
    return {};
  }
}

export function writeChoices(choices: FrontChoices): void {
  try {
    window.localStorage.setItem(FRONT_COLUMNS_KEY, serialiseChoices(choices));
  } catch {

  }
}
