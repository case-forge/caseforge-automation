
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { hubPostJson, isStubMode } from "@/lib/hubProxy";
import { STUB_MISSED_REFERRALS } from "@/lib/stubClients";
import { refuseCrossSiteWrite } from "@/lib/writeGuard";

export const dynamic = "force-dynamic";

export async function POST(request: NextRequest): Promise<Response> {
  const crossSite = refuseCrossSiteWrite(request);
  if (crossSite) return crossSite;
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;

  let payload: Record<string, unknown> = {};
  try {
    payload = await request.json();
  } catch {
    payload = {};
  }
  const name = String(payload.name ?? "").replace(/\s+/g, " ").trim().slice(0, 120);

  if (isStubMode()) {
    const words = name.toLowerCase().split(" ").filter(Boolean);
    const referrals = words.length
      ? STUB_MISSED_REFERRALS.filter((r) => words.every((w) => r.name.toLowerCase().includes(w.slice(0, 4))))
      : STUB_MISSED_REFERRALS;
    return Response.json({ referrals });
  }
  return hubPostJson(request, "/client-viewer/new-client/missed/scan", { name }, remoteUser);
}
