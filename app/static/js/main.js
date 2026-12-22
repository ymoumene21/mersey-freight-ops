import { getMeta } from "./api.js";
import { onOtherTab, unmarkChased } from "./chased.js";
import { setUpChat } from "./chat.js";
import { el, formatDate, plural } from "./dom.js";
import { setUpInvoices } from "./invoices.js";
import { setUpSheet } from "./sheet.js";
import { setUpSuppliers } from "./suppliers.js";

const { body } = document;
const byId = (id) => document.getElementById(id);
const sideBySide = matchMedia("(min-width: 48rem)"); // Queue and sheet both fit.
const docked = matchMedia("(min-width: 75rem)"); // The assistant fits too.

function showMode(meta) {
  const live = meta.mode === "live";
  const badge = byId("mode");
  badge.textContent = live ? `Live AI: ${meta.model}` : "Demonstration mode";
  badge.classList.add(meta.mode);
  badge.hidden = false;
  byId("mode-notice").hidden = live;
  byId("mode-notice").textContent =
    "Demonstration mode: no AI model is connected. Answers come from keyword rules running the same tools on the same data.";
  byId("data-note").textContent = `Data to ${formatDate(meta.data_as_of)}. `;
  byId("as-of").textContent = `Data to ${formatDate(meta.data_as_of)}`;
}

// --- Assistant: a docked column on wide screens, a modal drawer elsewhere ------------------------

function setUpAssistantPanel() {
  const toggle = byId("toggle-assistant");
  function set(open, focus = true) {
    const drawer = open && !docked.matches;
    body.dataset.assistant = open ? "open" : "closed";
    toggle.ariaExpanded = String(open);
    byId("assistant").role = drawer ? "dialog" : "complementary";
    byId("assistant").ariaModal = drawer ? "true" : null;
    byId("main").inert = drawer;
    byId("topbar").inert = drawer;
    if (focus) (open ? byId("chat-input") : toggle).focus();
  }
  const isOpen = () => body.dataset.assistant === "open";
  toggle.addEventListener("click", () => set(!isOpen()));
  byId("close-assistant").addEventListener("click", () => set(false));
  byId("assistant").addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !docked.matches) set(false);
  });
  docked.addEventListener("change", () => set(docked.matches, false));
  set(docked.matches, false);
  return { closeDrawer: () => !docked.matches && isOpen() && set(false, false) };
}

// --- Navigation: the address always names what is on screen --------------------------------------

function setUpNavigation(meta, assistant) {
  let current = null;
  const notice = byId("notice");
  const sheet = setUpSheet({ onChased });
  const invoices = setUpInvoices(meta.suppliers, { select: (id) => go(id), onChange: listChanged });
  const suppliers = setUpSuppliers({
    showInvoices: async (supplierId) => {
      await invoices.showSupplier(supplierId);
      const [first] = invoices.order();
      if (sideBySide.matches && first) go(first, true);
      else location.hash = "#/";
    },
  });

  // Side by side, moving through the queue should not fill the browser history.
  function go(id, newPage = !sideBySide.matches) {
    notice.replaceChildren();
    const address = `#/${encodeURIComponent(id)}`;
    if (newPage) {
      if (location.hash === address) route();
      else location.hash = address;
      return;
    }
    history.replaceState(null, "", address);
    route();
  }

  function updatePosition() {
    const order = invoices.order();
    const at = order.indexOf(current);
    byId("position").textContent = at < 0 ? "Not in this list" : `${at + 1} of ${order.length}`;
    byId("position").hidden = !current || !order.length;
    byId("previous").disabled = at <= 0;
    byId("next").disabled = at < 0 || at === order.length - 1;
  }

  function listChanged({ follow = false } = {}) {
    const order = invoices.order();
    if (follow && sideBySide.matches && current && !order.includes(current)) {
      notice.replaceChildren();
      if (order.length) return show(order[0]);
      current = null;
      history.replaceState(null, "", "#/");
      sheet.close();
    } else if (follow && sideBySide.matches && !current && order.length) return show(order[0]);
    updatePosition();
  }

  function step(by) {
    const order = invoices.order();
    const next = order[order.indexOf(current) + by];
    if (!next) return;
    notice.replaceChildren();
    show(next);
  }
  byId("previous").addEventListener("click", () => step(-1));
  byId("next").addEventListener("click", () => step(1));

  // Marking an invoice as chased takes it off the list and moves on to the next one.
  function onChased(ids, saved) {
    const order = invoices.order();
    const at = order.indexOf(current);
    const next = [...order.slice(at + 1), ...order.slice(0, Math.max(at, 0))].find((id) => !ids.includes(id));
    invoices.refresh();
    notice.replaceChildren();
    if (!ids.length) return;
    if (next) show(next);
    const undo = () => {
      unmarkChased(ids);
      notice.replaceChildren();
      invoices.refresh();
      show(ids[0]);
      byId("mark-chased").focus();
    };
    notice.append(
      ids.length === 1 ? `${ids[0]} marked as chased. ` : `${plural(ids.length, "invoice")} marked as chased. `,
      saved ? "" : "This browser blocked saving, so the mark will be lost on reload. ",
      el("button", { type: "button", class: "link", on: { click: undo } }, "Undo"));
  }

  function show(id, options = { focus: false }) {
    history.replaceState(null, "", `#/${encodeURIComponent(id)}`);
    route(options);
  }

  onOtherTab(() => {
    invoices.refresh();
    sheet.refresh();
  });

  function route({ focus = !sideBySide.matches, include } = {}) {
    const path = location.hash.startsWith("#/") ? decodeURIComponent(location.hash.slice(2)) : "";
    const view = path === "suppliers" ? "suppliers" : "invoices";
    const leavingSheet = body.dataset.pane === "sheet" && !path;
    body.dataset.view = view;
    document.dispatchEvent(new CustomEvent("view-shown", { detail: view }));
    byId("nav-invoices").ariaCurrent = view === "invoices" ? "page" : null;
    byId("nav-suppliers").ariaCurrent = view === "suppliers" ? "page" : null;
    if (view === "suppliers") {
      document.title = "Suppliers, Mersey Freight";
      suppliers.show();
      return;
    }
    const id = path || (sideBySide.matches ? (current ?? invoices.order()[0]) : null);
    body.dataset.pane = path ? "sheet" : "queue";
    document.title = `${id ?? "Invoices"}, Mersey Freight`;
    if (id) {
      if (!path) history.replaceState(null, "", `#/${encodeURIComponent(id)}`);
      current = id;
      invoices.setSelected(id);
      sheet.open(id, { focus: focus && Boolean(path), include });
    } else if (sideBySide.matches) sheet.close();
    updatePosition();
    if (leavingSheet && !sideBySide.matches) invoices.focusSelected();
  }

  addEventListener("hashchange", () => {
    if (location.hash === "" || location.hash.startsWith("#/")) route();
  });
  sideBySide.addEventListener("change", () => route({ focus: false }));
  document.addEventListener("open-invoice", ({ detail: id }) => {
    assistant.closeDrawer();
    notice.replaceChildren();
    history.pushState(null, "", `#/${encodeURIComponent(id)}`);
    route({ focus: true });
  });
  // The assistant's draft opens where every other draft is, with the same invoices chosen.
  document.addEventListener("open-draft", ({ detail: ids }) => {
    assistant.closeDrawer();
    notice.replaceChildren();
    const id = ids.includes(current) ? current : ids[0];
    history.pushState(null, "", `#/${encodeURIComponent(id)}`);
    route({ focus: true, include: ids });
  });
  return invoices.load().then(() => route({ focus: false }));
}

async function start() {
  document.querySelector(".skip-link").addEventListener("click", (event) => {
    event.preventDefault(); // The address is used for navigation.
    byId("main").focus();
  });
  const assistant = setUpAssistantPanel();
  try {
    const meta = await getMeta();
    showMode(meta);
    setUpChat(meta);
    await setUpNavigation(meta, assistant);
  } catch (error) {
    byId("queue-summary").textContent = "The workspace could not load.";
    byId("queue").replaceChildren(
      el("div", { class: "error", role: "alert" }, error.message,
        el("div", { class: "actions" },
          el("button", { type: "button", class: "button", on: { click: () => location.reload() } }, "Reload"))));
    byId("send").disabled = true;
  }
}

start();
