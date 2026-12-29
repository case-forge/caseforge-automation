
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { hubGetJson, hubPostJson, isStubMode } from "@/lib/hubProxy";
import { refuseCrossSiteWrite } from "@/lib/writeGuard";

export const dynamic = "force-dynamic";

const stubStore = new Map<string, Record<string, string>>();

function dashed(digits: string): string {
  return digits.replace(/(\d{4})(?=\d)/g, "$1-");
}

export async function GET(request: NextRequest): Promise<Response> {
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;
  const matterId = (request.nextUrl.searchParams.get("matter_id") ?? "").trim();
  if (!/^\d+$/.test(matterId)) return Response.json({ error: "matter_id is required" }, { status: 400 });
  if (isStubMode()) return Response.json({ matter_id: matterId, numbers: stubStore.get(matterId) ?? {} }, { headers: { "Cache-Control": "no-store" } });
  return hubGetJson(request, "/client-viewer/portal-case-numbers", { matter_id: matterId }, remoteUser);
}

export async function POST(request: NextRequest): Promise<Response> {
  const crossSite = refuseCrossSiteWrite(request);
  if (crossSite) return crossSite;
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;

  let payload: Record<string, unknown>;
  try {
    payload = await request.json();
  } catch {
    return Response.json({ error: "malformed request body" }, { status: 400 });
  }
  const matterId = String(payload?.matter_id ?? "").trim();
  const route = String(payload?.route ?? "").trim();
  const caseNumber = String(payload?.case_number ?? "").trim();
  if (!/^\d+$/.test(matterId) || !/^(c100|fl401)$/.test(route)) return Response.json({ error: "matter_id and route are required" }, { status: 400 });

  if (isStubMode()) {
    const digits = caseNumber.replace(/\D/g, "");
    if (caseNumber && digits.length !== 16) return Response.json({ detail: "a portal case number is 16 digits" }, { status: 422 });
    const held = { ...(stubStore.get(matterId) ?? {}) };
    const other = route === "c100" ? "fl401" : "c100";
    if (digits && held[other] === dashed(digits)) return Response.json({ detail: `that number is already saved as this matter's ${other.toUpperCase()}: a C100 and an FL401 have different numbers` }, { status: 422 });
    if (digits) held[route] = dashed(digits);
    else delete held[route];
    stubStore.set(matterId, held);
    return Response.json({ matter_id: matterId, numbers: held });
  }
  return hubPostJson(request, "/client-viewer/portal-case-numbers", { matter_id: matterId, route, case_number: caseNumber }, remoteUser);
}
