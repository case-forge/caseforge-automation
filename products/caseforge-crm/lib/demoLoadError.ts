
export const CRM_UNREACHABLE_TEXT = "Cannot reach CRM.";
export const GAME_DOWN_TEXT = "Game server is off.";

export function statusMessage(status: number): string {
  return status === 502 ? GAME_DOWN_TEXT : `Game error ${status}.`;
}

export function networkMessage(): string {
  return CRM_UNREACHABLE_TEXT;
}
