
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { editorFor } from "@/lib/editor";
import { hubGetJson, hubPostJson, isStubMode } from "@/lib/hubProxy";
import { refuseCrossSiteWrite } from "@/lib/writeGuard";

export const dynamic = "force-dynamic";

const stubCalled = new Map<string, { by: string; at: string }>();
const stubView = (matterId: string) => {
  const mark = stubCalled.get(matterId);
  return {
    matter_id: matterId,
    show: matterId === "9003",
    call_first: matterId === "9003" ? { name: "Demo Call Court", phone: "01632 960123", note: "Mon to Fri 9am to 5pm. Call within 24 hours, then email the application as separate attachments.", attendance: "" } : null,
    called: Boolean(mark),
    called_by: mark?.by ?? "",
    called_at: mark?.at ?? "",
  };
};

export async function GET(request: NextRequest): Promise<Response> {
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;
  const matterId = (request.nextUrl.searchParams.get("matter_id") ?? "").trim();
  if (!/^\d+$/.test(matterId)) return Response.json({ error: "matter_id must be a matter number" }, { status: 400 });
  if (isStubMode()) return Response.json(stubView(matterId));
  return hubGetJson(request, "/client-viewer/court-route", { matter_id: matterId }, remoteUser);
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
  const matterId = String(payload.matter_id ?? "").trim();
  if (!/^\d+$/.test(matterId)) return Response.json({ error: "matter_id must be a matter number" }, { status: 400 });
  if (typeof payload.called !== "boolean") return Response.json({ error: "called must be true or false" }, { status: 400 });
  const by = editorFor(remoteUser);
  if (isStubMode()) {
    if (matterId !== "9003") return Response.json({ error: "this matter is not at a call-first court" }, { status: 422 });
    if (payload.called) stubCalled.set(matterId, { by, at: new Date().toISOString() });
    else stubCalled.delete(matterId);
    return Response.json(stubView(matterId));
  }
  return hubPostJson(request, "/client-viewer/court-route/called", { matter_id: matterId, called: payload.called, by }, remoteUser);
}
