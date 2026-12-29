
import { NextRequest } from "next/server";
import { resolveIdentityForRoute } from "@/lib/accessIdentity";
import { hubGetJson, isStubMode } from "@/lib/hubProxy";
import { stubTodoClients } from "@/lib/stubTodos";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest): Promise<Response> {
  const { rejection, remoteUser } = await resolveIdentityForRoute(request.headers);
  if (rejection) return rejection;
  const q = (request.nextUrl.searchParams.get("q") ?? "").trim().slice(0, 300);
  if (!q) return Response.json({ clients: [] });
  if (isStubMode()) return Response.json({ clients: stubTodoClients(q) });
  return hubGetJson(request, "/client-viewer/todos/clients", { q }, remoteUser);
}
