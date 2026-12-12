
export type PortalField =
  | { kind: "text" | "textarea"; label: string; value: string; copy: boolean; optional?: boolean; note?: string; link?: string }
  | { kind: "date"; label: string; parts: { day: string; month: string; year: string }; copy: boolean; note?: string }
  | { kind: "select"; label: string; value: string; copy: boolean; options: string[]; note?: string }
  | { kind: "radio"; label: string; options: string[]; value: string; copy: false; note?: string }
  | { kind: "checkbox"; label: string; options: string[]; values: string[]; copy: false; note?: string };

export interface PortalPage {
  key: string;
  title: string;
  intro: string;

  entered: boolean;
  fields: PortalField[];
}

export interface PortalRoute {
  id: "c100" | "fl401";
  title: string;
  tasks?: { group: string; items: string[] }[];
  pages: PortalPage[];
}

export interface PortalPages {
  matter_id: string;
  client_name: string;
  court: string;
  orders: string[];
  contains_c8: boolean;
  generated_utc: string;
  routes: PortalRoute[];
}

export const C100_TASK_STATUS: Record<string, string> = {
  "Type of application": "Finished",
  "Hearing urgency": "Finished",
  "Applicant details": "Mandatory information added",
  "Respondent details": "Finished",
  "Child details": "",
  "Children and applicants": "",
  "Children and respondents": "",
  "Allegations of harm": "",
  "MIAM": "",
  "Other proceedings": "",
  "Other children not in the case": "",
  "Children and other people": "Cannot start yet",
  "International element": "Finished",
  "Litigation capacity": "Finished",
  "Welsh language requirements": "Finished",
  "View PDF application": "",
  "Submit and pay": "",
};

export const TASK_PAGE_KEYS: Record<string, string> = {
  "Type of application": "typeOfApplication",
  "Hearing urgency": "hearingUrgency",
  "Applicant details": "applicantDetails",
  "Respondent details": "respondentDetails",
  "Child details": "childDetails",
  "Other children not in the case": "otherChildren",
  "Children and applicants": "childrenApplicants",
  "Children and respondents": "childrenRespondents",
  "Allegations of harm": "allegationsOfHarm",
  "MIAM": "miam",
  "Other proceedings": "c100OtherProceedings",
  "Attending the hearing": "c100AttendingHearing",
  "International element": "c100InternationalElement",
  "Litigation capacity": "c100LitigationCapacity",
  "Welsh language requirements": "c100WelshLanguage",
  "View PDF application": "c100ViewPdf",
  "Submit and pay": "c100Submit",
};

export function stepKey(keys: string[], current: string, delta: -1 | 1): string {
  const at = keys.indexOf(current);
  if (at < 0) return "";
  return keys[at + delta] ?? "";
}

export interface PortalPosition {
  routeId: string;
  pageKey: string;
}

export function chooseStart(
  routes: { id: string; tasks?: unknown; pages: { key: string }[] }[],
  saved: PortalPosition | null,
  tasksKey: string,
): PortalPosition {
  const firstPage = (r: { tasks?: unknown; pages: { key: string }[] }) => (r.tasks ? tasksKey : r.pages[0]?.key ?? "");
  const wanted = saved ? routes.find((r) => r.id === saved.routeId) : undefined;
  if (wanted && saved && ((wanted.tasks && saved.pageKey === tasksKey) || wanted.pages.some((pg) => pg.key === saved.pageKey))) return saved;
  const first = routes[0];
  return first ? { routeId: first.id, pageKey: firstPage(first) } : { routeId: "", pageKey: "" };
}

export function caseDigits(text: string): string {
  const digits = text.replace(/\D/g, "");
  return digits.length === 16 ? digits : "";
}

export function caseDashed(digits: string): string {
  return digits.replace(/(\d{4})(?=\d)/g, "$1-");
}

export async function copyText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {

  }
  try {
    const box = document.createElement("textarea");
    box.value = text;
    box.setAttribute("readonly", "");
    box.style.position = "fixed";
    box.style.opacity = "0";
    document.body.appendChild(box);
    box.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(box);
    return ok;
  } catch {
    return false;
  }
}
