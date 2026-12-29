
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { refuseUnlessDev } from "@/lib/crmRole";
import { hubGetJson, hubPostJson, isStubMode, readJsonObject } from "@/lib/hubProxy";
import { STUB_MODELS_ADMIN_COOKIE } from "@/lib/stubModelRoles";
import { stubSaveSendGateSafelist, stubSendGateSafelist } from "@/lib/stubSendGateSafelist";
import { refuseCrossSiteWrite } from "@/lib/writeGuard";

export const dynamic = "force-dynamic";

const HUB_PATH = "/client-viewer/settings/send-gate-safelist";

export async function GET(request: NextRequest): Promise<Response> {
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;
  if (isStubMode()) return Response.json(stubSendGateSafelist());
  return hubGetJson(request, HUB_PATH, {}, remoteUser);
}

export async function PUT(request: NextRequest): Promise<Response> {
  const notDev = await refuseUnlessDev(request);
  if (notDev) return notDev;
  const crossSite = refuseCrossSiteWrite(request);
  if (crossSite) return crossSite;
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;
  const body = await readJsonObject(request);
  const ticked = body?.ticked;
  if (!body || !Array.isArray(ticked) || !ticked.every((k) => typeof k === "string")) return Response.json({ error: "malformed request body" }, { status: 400 });
  if (isStubMode()) {
    const isAdmin = request.cookies.get(STUB_MODELS_ADMIN_COOKIE)?.value !== "0";
    const done = stubSaveSendGateSafelist(ticked as string[], isAdmin);
    return Response.json(done.ok ? done.view : { error: done.message }, { status: done.ok ? 200 : done.status });
  }
  return hubPostJson(request, HUB_PATH, { ticked }, remoteUser, {}, "PUT");
}
