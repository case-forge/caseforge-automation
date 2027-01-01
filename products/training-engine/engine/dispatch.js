
import { caseflowMoved, recorded, sendWaiting, stageBack, stageForward, stepAgain, stepBack } from "./history.js";

export function str(v) { return String(v ?? ""); }

export const ACTIONS = {
  "select-email": (api, a) => api.helpers.selectEmail(str(a.id)),
  "delete-email": (api, a) => api.fns.deleteEmail(str(a.id)),
  "new-matter": (api) => api.fns.addMatterBatch(),
  "sort-folders": (api) => api.fns.toggleFolderSort(),
  "draft-send": (api) => sendWaiting(api),
  "toggle-folder": (api, a) => api.fns.toggleFolder(str(a.id)),
  "select-folder": (api, a) => api.fns.selectFolder(str(a.id)),
  "extract-zip": (api, a) => api.fns.extractZip(str(a.id)),
  "preview-name": (api, a) => api.fns.previewDocumentByName(str(a.name)),
  "preview-node": (api, a) => {
    const email = api.fns.activeEmail();
    const node = email && email.workspace.root ? api.fns.findNode(email.workspace.root, str(a.id)) : null;
    if (node) api.fns.previewDocumentByName(node.name);
  },
  "modal-close": (api) => api.fns.closeModal(),

  "reset-all": (api) => api.fns.resetAllCases(),
  "close-case": (api, a) => api.fns.closeCase(str(a.kind)),
  "caseflow-next": (api) => recorded(api, () => api.fns.caseflowNext(api.fns.activeEmail()), caseflowMoved),
  "stage-jump": (api, a) => recorded(api, () => api.fns.advanceSelectedMatter(str(a.value)), () => Boolean(a.value), true),

  "move-email": (api, a) => {
    const from = api.state.emails.findIndex((email) => email.referral.id === str(a.id));
    if (from < 0) return;
    const list = [...api.state.emails];
    const [moved] = list.splice(from, 1);
    list.splice(Math.max(0, Math.min(list.length, Math.trunc(Number(a.to)) || 0)), 0, moved);
    api.state.emails = list;
    api.fns.render();
  },

  "step-back": (api, a) => stepBack(api, str(a.id)),
  "step-again": (api, a) => stepAgain(api, str(a.id)),
  "stage-back": (api, a) => stageBack(api, str(a.id)),
  "stage-forward": (api, a) => stageForward(api, str(a.id)),
};

export function handlerFor(type) {
  return ACTIONS[type] || null;
}
