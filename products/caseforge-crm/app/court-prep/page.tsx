
import { redirect } from "next/navigation";

export default function CourtPrepPage() {
  redirect("/status-board?view=hearings");
}
