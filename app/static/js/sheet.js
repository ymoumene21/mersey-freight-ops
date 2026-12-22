// The selected invoice: what was ordered, what was billed, what to say to the supplier.

import { draftEmail, getDiscrepancies, getInvoice } from "./api.js";
import { chasedOn, markChased, unmarkChased } from "./chased.js";
import { INVOICE_STATUS, el, errorView, formatDate, formatPounds, pence, plural, signedPounds, skeleton, sumPounds, withRecords } from "./dom.js";
import { copyEmail, emailView } from "./email.js";
import { groupByInvoice } from "./invoices.js";

const absolute = (value) => value.replace("-", "");

function verdict(invoice) {
  const [first] = invoice.findings;
  if (!first) return `Matches ${invoice.basis_id}`;
  const amount = formatPounds(absolute(invoice.difference_gbp));
  if (first.type === "duplicate_invoice") return `${amount} billed twice, already on ${invoice.basis_id}`;
  if (first.type === "missing_purchase_order") return `${amount} billed without an order`;
  const difference = pence(invoice.difference_gbp);
  if (!difference) return `The total agrees with ${invoice.basis_id}, but its lines do not`;
  return `${amount} ${difference > 0 ? "over" : "under"}billed against ${invoice.basis_id}`;
}

function deliveryText({ promised_date: promised, delivered_date: delivered, days_late: late }) {
  if (!delivered) return `Due ${formatDate(promised)}, not received`;
  return `${formatDate(delivered)}, ${late ? `${plural(late, "day")} late` : "on time"}`;
}

function facts(invoice) {
  const order = invoice.quoted_order
    ? `${invoice.quoted_order}${invoice.order_date ? `, placed ${formatDate(invoice.order_date)}` : ", no matching order"}`
    : "None quoted";
  const rows = [
    ["Supplier's reference", invoice.supplier_reference],
    ["Invoice date", formatDate(invoice.invoice_date)],
    ["Status", INVOICE_STATUS[invoice.invoice_status]],
    ["Purchase order", invoice.basis === "none" ? el("span", { class: "wrong" }, withRecords(order)) : withRecords(order)],
    ...invoice.deliveries.map((d) => ["Delivered", deliveryText(d)]),
  ];
  return el("dl", { class: "facts" }, rows.map(([label, value]) => el("div", {}, el("dt", {}, label), el("dd", {}, value))));
}

// --- Line by line --------------------------------------------------------------------------------

function columnsFor(invoice) {
  const quantity = (value) => (value === null ? "None" : value.toLocaleString("en-GB"));
  const price = (value) => (value === null ? "None" : formatPounds(value));
  const flagged = (value, note) => [value, note && el("span", { class: "flag" }, note)];
  const billed = { label: "Billed", cell: (l) => quantity(l.quantity) };
  const difference = { label: "Difference", cell: (l) => (pence(l.difference_gbp) ? el("strong", {}, signedPounds(l.difference_gbp)) : "None") };
  if (invoice.basis === "none") {
    return [billed, { label: "Unit price", cell: (l) => price(l.price_gbp) }, { label: "Amount", cell: (l) => flagged(price(l.amount_gbp), "no order"), wrong: () => true }];
  }
  if (invoice.basis === "invoice") {
    return [
      { label: `On ${invoice.basis_id}`, cell: (l) => quantity(l.expected_quantity) },
      { label: "Billed again", cell: (l) => flagged(quantity(l.quantity), l.expected_quantity !== null && "already billed"), wrong: (l) => l.expected_quantity !== null },
      { label: "Unit price", cell: (l) => price(l.price_gbp) },
      difference,
    ];
  }
  const over = (l) => l.quantity - Math.max(0, (l.expected_quantity ?? 0) - l.billed_before);
  const gap = (l) => (l.expected_price_gbp === null ? 0 : pence(l.price_gbp) - pence(l.expected_price_gbp));
  return [
    { label: "Ordered", cell: (l) => quantity(l.expected_quantity) },
    { label: "Billed before", cell: (l) => quantity(l.billed_before) },
    { ...billed, cell: (l) => flagged(quantity(l.quantity), over(l) > 0 && `${over(l).toLocaleString("en-GB")} over`), wrong: (l) => over(l) > 0 },
    { label: "Order price", cell: (l) => price(l.expected_price_gbp) },
    {
      label: "Billed price",
      cell: (l) => flagged(price(l.price_gbp), gap(l) !== 0 && signedPounds(sumPounds([l.price_gbp, `-${l.expected_price_gbp}`]))),
      wrong: (l) => gap(l) !== 0,
    },
    difference,
  ];
}

function reconciliation(invoice) {
  const columns = columnsFor(invoice);
  const cell = (tag, options, ...children) => el(tag, { role: "cell", ...options }, ...children);
  const total = (label, value, className = "") =>
    el("tr", { role: "row", class: className },
      el("th", { scope: "row", role: "rowheader", colSpan: columns.length }, label), cell("td", { class: "number" }, value));
  const supportedBy = {
    order: `${invoice.basis_id} supports`,
    invoice: "Payable on this invoice",
    none: "Payable without an order",
  }[invoice.basis];
  return el("table", { class: `lines basis-${invoice.basis}`, role: "table", ariaLabel: `${invoice.invoice_id} line by line` },
    el("thead", { role: "rowgroup" }, el("tr", { role: "row" },
      el("th", { scope: "col", role: "columnheader" }, "Item"),
      columns.map((c) => el("th", { scope: "col", role: "columnheader", class: "number" }, withRecords(c.label))))),
    el("tbody", { role: "rowgroup" }, invoice.lines.map((line) => el("tr", { role: "row" },
      el("th", { scope: "row", role: "rowheader" }, line.description),
      columns.map((c) => cell("td", { class: `number ${c.wrong?.(line) ? "wrong" : ""}`, data: { label: c.label } }, c.cell(line)))))),
    el("tfoot", { role: "rowgroup" },
      total("Invoice total", formatPounds(invoice.invoice_total_gbp)),
      total(withRecords(supportedBy), formatPounds(invoice.supported_total_gbp)),
      total("Difference", signedPounds(invoice.difference_gbp), "result-row")));
}

// --- Letter --------------------------------------------------------------------------------------

// One draft per supplier: their other open invoices can go in the same email.
function letterSection(state, changed) {
  const { invoice } = state;
  const section = el("section", { ariaLabel: "Email to supplier" }, el("h3", { tabIndex: -1 }, "Email to supplier"));
  if (!invoice.findings.length) section.append(el("p", {}, "Nothing to raise with the supplier."));
  else if (!invoice.outstanding) section.append(el("p", {}, `${invoice.supplier} has credited this invoice, so there is nothing to raise.`));
  if (!state.canChase) return section;

  const choices = el("div");
  const content = el("div", { class: "letter" });
  section.append(choices, content);
  let latest = 0;

  async function draft() {
    const request = ++latest;
    state.draft = null;
    changed();
    content.replaceChildren(el("p", { class: "working" }, "Drafting the email"));
    try {
      const result = await draftEmail([invoice.invoice_id, ...state.included.keys()]);
      if (request !== latest) return; // The choice of invoices has changed since.
      state.draft = result;
      state.view = emailView(result);
      content.replaceChildren(state.view);
    } catch (error) {
      if (request !== latest) return;
      content.replaceChildren(errorView(error, draft));
    }
    changed();
  }

  function choice(other) {
    const id = other.invoice_id;
    const input = el("input", { type: "checkbox", checked: state.included.has(id) });
    input.addEventListener("change", () => {
      if (input.checked) state.included.set(id, other.difference);
      else state.included.delete(id);
      draft();
    });
    const chased = chasedOn(id, other.difference) ? ", already chased" : "";
    return el("label", {}, input, el("span", {}, withRecords(id), `, ${formatPounds(other.difference)}${chased}`));
  }

  state.include = (ids) => {
    state.included = new Map(state.others.filter((o) => ids.includes(o.invoice_id)).map((o) => [o.invoice_id, o.difference]));
    if (state.others.length) {
      choices.replaceChildren(el("fieldset", { class: "also" },
        el("legend", {}, "Also raise in this email"), state.others.map(choice)));
    }
    return draft();
  };
  return section;
}

function sheetView(state, changed) {
  const { invoice } = state;
  const recover = invoice.invoice_status === "paid" && pence(invoice.difference_gbp) > 0;
  return [
    el("header", { class: "sheet-head" },
      el("h2", { tabIndex: -1 },
        el("span", { class: "sheet-ref" }, el("strong", {}, invoice.invoice_id), ` ${invoice.supplier}`), " ",
        el("span", { class: "verdict" }, withRecords(verdict(invoice)))),
      recover ? el("p", { class: "recover" }, "Already paid, so the overcharge needs recovering.") : null,
      facts(invoice)),
    el("section", { ariaLabel: "Reconciliation" },
      reconciliation(invoice),
      invoice.supplier_note
        ? el("figure", { class: "supplier-note" },
            el("figcaption", {}, "Note written by the supplier, not verified"),
            el("blockquote", {}, invoice.supplier_note))
        : null),
    letterSection(state, changed),
  ];
}

export function setUpSheet({ onChased }) {
  const sheet = document.getElementById("sheet");
  const content = document.getElementById("sheet-content");
  const actions = document.getElementById("sheet-actions");
  const copy = document.getElementById("copy-email");
  const mark = document.getElementById("mark-chased");
  const status = document.getElementById("action-status");
  const copied = new Set(); // Emails copied since the page was opened, by the invoices they cover.
  let latest = 0;
  let shown = null;
  let state = null; // Null while an invoice loads, so the buttons cannot act on the one before.

  const emailKey = () => state.draft?.invoice_ids.toSorted().join();

  // While loading, the buttons stay in place and keep the keyboard focus, but do nothing.
  function showActions(message) {
    copy.ariaDisabled = String(!state?.draft);
    mark.ariaDisabled = String(!state);
    if (!state) return;
    actions.hidden = !state.canChase;
    const { invoice, included } = state;
    const date = chasedOn(invoice.invoice_id, invoice.difference_gbp);
    const isCopied = copied.has(emailKey());
    mark.textContent = date ? "Undo chased" : included.size ? `Mark ${included.size + 1} as chased` : "Mark as chased";
    copy.classList.toggle("primary", !date && !isCopied);
    mark.classList.toggle("primary", !date && isCopied);
    status.textContent = message
      ?? (date ? `Chased ${formatDate(date)}.` : isCopied ? "Copied. Not sent." : "Draft only. Not sent.");
  }

  copy.addEventListener("click", async () => {
    if (!state?.draft) return;
    const { draft, view } = state;
    const key = emailKey();
    const worked = await copyEmail(draft, view);
    if (worked) copied.add(key);
    if (state?.draft === draft) showActions(worked ? "Copied. Not sent." : "Copying was blocked. The text is selected, press Ctrl+C or Cmd+C.");
  });

  mark.addEventListener("click", (event) => {
    // The next invoice takes this one's place, so a double click must not mark that too.
    if (!state || event.detail > 1) return;
    const { invoice, included } = state;
    if (chasedOn(invoice.invoice_id, invoice.difference_gbp)) {
      unmarkChased([invoice.invoice_id]);
      onChased([]);
      showActions();
      return;
    }
    const marked = [{ id: invoice.invoice_id, difference: invoice.difference_gbp },
      ...[...included].map(([id, difference]) => ({ id, difference }))];
    const saved = markChased(marked);
    showActions();
    onChased(marked.map((m) => m.id), saved);
  });

  // Scrolls once the draft is in place. Before that the page is too short.
  async function showLetter(target, ids) {
    const heading = content.querySelector("h3");
    heading.focus({ preventScroll: true });
    await target.include(ids);
    if (state === target) heading.scrollIntoView({ block: "start" });
  }

  async function open(id, { focus = false, include } = {}) {
    if (id === shown && state) {
      if (include) showLetter(state, include);
      else if (focus) content.querySelector("h2")?.focus();
      showActions();
      return;
    }
    const request = ++latest;
    content.setAttribute("aria-busy", "true");
    if (!shown) content.replaceChildren(skeleton(6));
    shown = id;
    state = null;
    showActions();
    let view;
    let next = null;
    try {
      const invoice = await getInvoice(id);
      const canChase = invoice.outstanding && invoice.findings.length > 0;
      const related = canChase ? await getDiscrepancies({ supplier_id: invoice.supplier_id, status: "outstanding" }) : { items: [] };
      if (request !== latest) return; // Another invoice has been chosen since.
      next = { invoice, canChase, included: new Map(), draft: null, others: groupByInvoice(related.items).filter((o) => o.invoice_id !== id) };
      view = sheetView(next, () => state === next && showActions());
      document.dispatchEvent(new CustomEvent("invoice-shown", { detail: invoice }));
    } catch (error) {
      if (request !== latest) return;
      actions.hidden = true;
      document.dispatchEvent(new CustomEvent("invoice-shown", { detail: null }));
      view = [el("h2", { tabIndex: -1 }, id), errorView(error, () => open(id, { focus: true }))];
    }
    state = next;
    content.replaceChildren(...view);
    content.setAttribute("aria-busy", "false");
    sheet.scrollTop = 0;
    if (state) showActions();
    if (include && state?.canChase) showLetter(state, include);
    else {
      if (state?.canChase) state.include([]);
      if (focus) content.querySelector("h2").focus();
    }
  }

  function close() {
    latest += 1;
    shown = null;
    state = null;
    actions.hidden = true;
    content.setAttribute("aria-busy", "false");
    content.replaceChildren(el("p", {}, "No invoice is open."));
    document.dispatchEvent(new CustomEvent("invoice-shown", { detail: null }));
  }
  return { open, close, refresh: () => state && showActions() };
}
