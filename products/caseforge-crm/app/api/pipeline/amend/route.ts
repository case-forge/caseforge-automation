
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { editorFor } from "@/lib/editor";
import { AMEND_HUB_PATHS, checkAmendRequest, hubBodyFor } from "@/lib/amendRound";
import { hubGetJson, hubPostJson, isStubMode } from "@/lib/hubProxy";
import { stubAmendApprove, stubAmendDiscard, stubAmendManualPage, stubAmendPrepare } from "@/lib/stubPipeline";
import { refuseCrossSiteWrite } from "@/lib/writeGuard";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest): Promise<Response> {
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;
  const matterId = (request.nextUrl.searchParams.get("matter_id") ?? "").trim();
  if (!/^\d{1,20}$/.test(matterId)) return Response.json({ error: "matter_id is required" }, { status: 400 });
  const by = editorFor(remoteUser);
  if (!by) return Response.json({ error: "type your name first" }, { status: 400 });
  if (isStubMode()) return Response.json(stubAmendManualPage(matterId));
  return hubGetJson(request, "/client-viewer/pipeline/amend/manual", { matter_id: matterId, by }, remoteUser);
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
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return Response.json({ error: "malformed request body" }, { status: 400 });

  const checked = checkAmendRequest({ ...payload, by: editorFor(remoteUser) });
  if ("error" in checked) return Response.json({ error: checked.error }, { status: 400 });
  const body = checked.body;

  if (isStubMode()) {
    const out =
      body.action === "manual"
        ? stubAmendPrepare(body.matter_id, body.by, "Edited on the Manually edit page.")
        : body.action === "prepare"
        ? stubAmendPrepare(body.matter_id, body.by, body.email_text)
        : body.action === "approve"
          ? stubAmendApprove(body.matter_id, body.by, body.round, body.answers, body.keep_original, body.edits)
          : stubAmendDiscard(body.matter_id, body.by, body.round);
    return "error" in out ? Response.json(out, { status: 422 }) : Response.json(out);
  }
  return hubPostJson(request, AMEND_HUB_PATHS[body.action], hubBodyFor(body), remoteUser);
}
