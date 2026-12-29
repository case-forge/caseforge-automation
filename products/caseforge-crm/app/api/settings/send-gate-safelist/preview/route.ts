
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { refuseUnlessDev } from "@/lib/crmRole";
import { hubGetJson, isStubMode } from "@/lib/hubProxy";
import { previewPage, type EmailPreview } from "@/lib/sendGatePreview";
import { stubSendGatePreview } from "@/lib/stubSendGateSafelist";

export const dynamic = "force-dynamic";

const HEADERS = {
  "Content-Type": "text/html; charset=utf-8",
  "Cache-Control": "no-store",
  "Content-Security-Policy": "default-src 'none'; img-src https: data:; style-src 'unsafe-inline'; frame-ancestors 'self'; sandbox allow-popups allow-popups-to-escape-sandbox",
};

export async function GET(request: NextRequest): Promise<Response> {
  const notDev = await refuseUnlessDev(request);
  if (notDev) return notDev;
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;
  const key = request.nextUrl.searchParams.get("key") ?? "";
  if (!/^[a-z_]{1,60}$/.test(key)) return Response.json({ error: "Say which email" }, { status: 400 });
  const version = request.nextUrl.searchParams.get("version") ?? "";
  if (!/^[a-z0-9]{0,10}$/.test(version)) return Response.json({ error: "Say which version" }, { status: 400 });
  if (isStubMode()) return new Response(previewPage(await stubSendGatePreview(key, version)), { headers: HEADERS });
  const answer = await hubGetJson(request, "/client-viewer/settings/send-gate-safelist/preview", { key, version }, remoteUser);
  const email = answer.ok ? ((await answer.json()) as EmailPreview) : null;
  return new Response(previewPage(email), { status: answer.ok ? 200 : answer.status, headers: HEADERS });
}
