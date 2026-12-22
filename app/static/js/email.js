import { el, withRecords } from "./dom.js";

export function emailView(draft) {
  return el("div", { class: "email" },
    el("dl", {},
      el("dt", {}, "To"), el("dd", {}, `${draft.supplier} <${draft.to}>`),
      el("dt", {}, "Subject"), el("dd", {}, withRecords(draft.subject))),
    el("div", { class: "body" }, withRecords(draft.body)));
}

// Returns whether the browser allowed it. If not, the text is left selected for a manual copy.
export async function copyEmail(draft, view) {
  try {
    if (!navigator.clipboard || !window.isSecureContext) throw new Error("Clipboard unavailable");
    await navigator.clipboard.writeText(`To: ${draft.to}\nSubject: ${draft.subject}\n\n${draft.body}`);
    return true;
  } catch {
    window.getSelection().selectAllChildren(view.querySelector(".body"));
    return false;
  }
}
