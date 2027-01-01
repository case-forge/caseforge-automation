
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { editorFor } from "@/lib/editor";
import { asText, hubIdentityHeaders, readJsonObject, refuseNonText } from "@/lib/hubProxy";
import { refuseCrossSiteWrite } from "@/lib/writeGuard";

export const dynamic = "force-dynamic";

export async function POST(request: NextRequest): Promise<Response> {
  const crossSite = refuseCrossSiteWrite(request);
  if (crossSite) return crossSite;
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) {
    return rejection;
  }

  const payload = await readJsonObject(request);
  if (!payload) return Response.json({ error: "malformed request body" }, { status: 400 });
  const notText = refuseNonText(payload, ["note"]);
  if (notText) return notText;
  const matterId = asText(payload.matter_id);
  const childId = asText(payload.child_id);
  const editedBy = editorFor(remoteUser);
  if (!matterId || !childId) {
    return Response.json({ error: "matter_id and child_id are both required" }, { status: 400 });
  }

  const body = { matter_id: matterId, child_id: childId, edited_by: editedBy, note: asText(payload.note) };

  if (process.env.CASEFORGE_HUB_API_STUB === "1") {
    return Response.json({ removed: true, child_id: childId }, { status: 200 });
  }

  const hubUrl = process.env.CASEFORGE_HUB_API_URL;
  const token = process.env.CASEFORGE_CHAT_API_TOKEN;
  if (!hubUrl || !token) {
    return Response.json(
      { error: "CASEFORGE_HUB_API_URL/CASEFORGE_CHAT_API_TOKEN not configured on the server" },
      { status: 503 },
    );
  }

  let upstream: Response;
  try {
    upstream = await fetch(new URL("/client-viewer/children/remove", hubUrl), {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, ...(await hubIdentityHeaders(request, remoteUser)), "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: request.signal,
      cache: "no-store",
    });
  } catch {
    return Response.json({ error: "upstream request failed" }, { status: 502 });
  }

  if (!upstream.ok) {
    let message = "upstream request failed";
    try {
      const errBody = await upstream.json();
      if (typeof errBody?.detail === "string") message = errBody.detail;
      else if (Array.isArray(errBody?.detail)) {
        const reasons = errBody.detail.map((d: { msg?: unknown }) => (typeof d?.msg === "string" ? d.msg : "")).filter(Boolean);
        if (reasons.length > 0) message = reasons.join("; ");
      }
    } catch {

    }
    return Response.json({ error: message }, { status: upstream.status });
  }

  let responseBody: { removed: boolean; child_id: string };
  try {
    responseBody = await upstream.json();
  } catch {
    return Response.json({ error: "upstream returned a malformed response" }, { status: 502 });
  }

  return Response.json(responseBody, { status: 200 });
}
