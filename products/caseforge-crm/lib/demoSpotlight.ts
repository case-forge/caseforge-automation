
export type SpotStep = "demo" | "client" | "done";
export type Spot = { step: SpotStep; lit: boolean };

export const SPOT_START: Spot = { step: "demo", lit: true };

export function spotFor(spot: Spot, page: { windowsOpen: boolean; clients: number }): Spot {
  const step: SpotStep = spot.step === "done" || page.clients > 0 ? "done" : page.windowsOpen ? "client" : "demo";
  return step === spot.step ? spot : { step, lit: step !== "done" };
}

export function spotClicked(spot: Spot, on: "target" | "button" | "elsewhere"): Spot {
  if (spot.step === "done") return spot;
  const lit = spot.lit ? false : on === "button";
  return lit === spot.lit ? spot : { ...spot, lit };
}
