
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { refuseUnlessDev } from "@/lib/crmRole";
import { hubGetJson, hubPostJson, isStubMode, readJsonObject } from "@/lib/hubProxy";
import { STUB_OPEN_REPORTS } from "@/lib/stubBugReports";
import { refuseCrossSiteWrite } from "@/lib/writeGuard";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest): Promise<Response> {
  const notDev = await refuseUnlessDev(request);
  if (notDev) return notDev;
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;
  if (isStubMode()) return Response.json({ items: STUB_OPEN_REPORTS });
  return hubGetJson(request, "/client-viewer/bug-reports", {}, remoteUser);
}

export async function POST(request: NextRequest): Promise<Response> {
  const refused = refuseCrossSiteWrite(request);
  if (refused) return refused;
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;
  const body = await readJsonObject(request);
  if (!body || typeof body.image !== "string") return Response.json({ error: "No picture was sent" }, { status: 400 });
  if (isStubMode()) return Response.json({ saved: "demo.png" });
  return hubPostJson(request, "/client-viewer/bug-reports", body, remoteUser);
}
