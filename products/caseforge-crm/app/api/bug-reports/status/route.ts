
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { refuseUnlessDev } from "@/lib/crmRole";
import { hubPostJson, isStubMode, readJsonObject } from "@/lib/hubProxy";
import { STUB_OPEN_REPORTS } from "@/lib/stubBugReports";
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
  const reportId = typeof body?.report_id === "string" ? body.report_id : "";
  const status = body?.status;
  if (!reportId || (status !== "open" && status !== "done")) return Response.json({ error: "Say which report, and open or done" }, { status: 400 });
  if (isStubMode()) return Response.json({ ...STUB_OPEN_REPORTS[0], report_id: reportId, status });
  return hubPostJson(request, "/client-viewer/bug-reports/status", { report_id: reportId, status }, remoteUser);
}
