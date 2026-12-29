// Types for lib/forwardedFor.mjs (plain JavaScript so server.mjs can load it without a build).
import type { IncomingMessage } from "node:http";

export function pinForwardedFor(req: Pick<IncomingMessage, "headers"> & { socket?: { remoteAddress?: string } }): void;
export function parseListenArgs(argv: string[], env?: Record<string, string | undefined>): { hostname: string; port: number };
