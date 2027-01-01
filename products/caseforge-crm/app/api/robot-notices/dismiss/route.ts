
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { editorFor } from "@/lib/editor";
import { asText, hubPostJson, isStubMode, readJsonObject } from "@/lib/hubProxy";
import { stubDismissRobotNotice } from "@/lib/stubRobot";
import { refuseCrossSiteWrite } from "@/lib/writeGuard";

export const dynamic = "force-dynamic";

export async function POST(request: NextRequest): Promise<Response> {
  const crossSite = refuseCrossSiteWrite(request);
  if (crossSite) return crossSite;
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;

  const payload = await readJsonObject(request);
  if (!payload) return Response.json({ error: "malformed request body" }, { status: 400 });
  const noticeId = asText(payload.notice_id);
  if (!noticeId) return Response.json({ error: "notice_id is required" }, { status: 400 });
  const by = editorFor(remoteUser);
  if (isStubMode()) return Response.json(stubDismissRobotNotice(noticeId));
  return hubPostJson(request, "/client-viewer/robot-notices/dismiss", { notice_id: noticeId, by }, remoteUser);
}
