
import { readFile } from "node:fs/promises";
import path from "node:path";
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { hubGetJson, isStubMode } from "@/lib/hubProxy";
import sample from "@/lib/stubPortalPages.json";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest): Promise<Response> {
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;
  const matterId = (request.nextUrl.searchParams.get("matter_id") ?? "").trim();
  if (!matterId) return Response.json({ error: "matter_id is required" }, { status: 400 });
  if (isStubMode()) {
    const dir = process.env.PORTAL_PREVIEW_DIR;
    if (dir && /^[0-9]+$/.test(matterId)) {
      try {
        const real = JSON.parse(await readFile(path.join(dir, `${matterId}.json`), "utf8"));
        return Response.json(real, { headers: { "Cache-Control": "no-store" } });
      } catch {

      }
    }
    return Response.json({ ...sample, matter_id: matterId }, { headers: { "Cache-Control": "no-store" } });
  }
  return hubGetJson(request, "/client-viewer/portal-pages", { matter_id: matterId }, remoteUser);
}
