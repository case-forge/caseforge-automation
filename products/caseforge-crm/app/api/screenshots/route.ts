
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { refuseUnlessDev } from "@/lib/crmRole";
import { hubPostJson, isStubMode, readJsonObject } from "@/lib/hubProxy";
import { refuseCrossSiteWrite } from "@/lib/writeGuard";

export const dynamic = "force-dynamic";

export async function POST(request: NextRequest): Promise<Response> {
  const refused = refuseCrossSiteWrite(request);
  if (refused) return refused;
  const notDev = await refuseUnlessDev(request);
  if (notDev) return notDev;
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;
  const body = await readJsonObject(request);
  if (!body || typeof body.image !== "string") return Response.json({ error: "No picture was sent" }, { status: 400 });
  if (isStubMode()) return Response.json({ saved: "demo.png" });
  return hubPostJson(request, "/client-viewer/screenshots", body, remoteUser);
}
