
import { NextRequest } from "next/server";
import { editorFor } from "@/lib/editor";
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

  let payload: Record<string, unknown>;
  try {
    payload = await request.json();
  } catch {
    return Response.json({ error: "malformed request body" }, { status: 400 });
  }
  const ids = Array.isArray(payload.message_ids) ? payload.message_ids.map((v) => String(v)).filter(Boolean) : [];
  if (ids.length === 0) return Response.json({ error: "Pick at least one referral." }, { status: 400 });
  if (ids.length > 10) return Response.json({ error: "Pick at most 10 at a time." }, { status: 400 });
  const by = editorFor(remoteUser);

  if (isStubMode()) {
    return Response.json({
      results: ids.map((id) => ({
        message_id: id,
        name: STUB_MISSED_REFERRALS.find((r) => r.message_id === id)?.name ?? "",
        status: "inserted",
        matter_id: 9000,
        made: true,
        message: "Client made. Case flow makes their folder and statement draft within about 15 minutes.",
      })),
    });
  }
  return hubPostJson(request, "/client-viewer/new-client/missed/create", { message_ids: ids, by }, remoteUser);
}
