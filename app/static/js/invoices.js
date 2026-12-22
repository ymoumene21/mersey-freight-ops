// The queue: one line per invoice, whatever number of problems it has.

import { getDiscrepancies } from "./api.js";
import { chasedOn } from "./chased.js";
import { INVOICE_STATUS, SHORT_TYPES, TYPE_LABELS, el, errorView, formatDate, formatPounds, pence, plural, skeleton, sortableTable, sumPounds } from "./dom.js";

const STATUS_WORDS = { chased: "chased ", outstanding: "open ", credited: "credited " };

// Only what needs attention: most invoices are simply received, so that is left out.
function rowStatus(invoice) {
  if (chasedOn(invoice.invoice_id, invoice.difference)) return "Chased";
  if (invoice.invoice_status === "received") return null;
  const recover = invoice.invoice_status === "paid" && pence(invoice.difference) > 0;
  return recover ? el("strong", { class: "recover" }, "Paid, recover") : INVOICE_STATUS[invoice.invoice_status];
}

export function groupByInvoice(items) {
  const groups = new Map();
  for (const item of items) groups.set(item.invoice_id, [...(groups.get(item.invoice_id) ?? []), item]);
  return [...groups.values()].map((findings) => ({
    ...findings[0],
    difference: sumPounds(findings.map((f) => f.financial_difference_gbp)),
    types: [...new Set(findings.map((f) => f.type))],
    affected: findings.map((f) => f.financial_difference_gbp.replace("-", "")),
  }));
}

export function setUpInvoices(suppliers, { select, onChange }) {
  const form = document.getElementById("filters");
  const types = document.getElementById("types");
  const queue = document.getElementById("queue");
  const summary = document.getElementById("queue-summary");
  form.elements.supplier_id.append(...suppliers.map((s) => el("option", { value: s.id }, s.name)));

  const counts = {};
  types.append(...[["", "All"], ...Object.entries(SHORT_TYPES)].map(([value, label]) => {
    counts[value] = el("span", { class: "count" });
    return el("label", { title: TYPE_LABELS[value] ?? "All problems" },
      el("input", { type: "radio", name: "type", value, defaultChecked: !value }),
      el("span", {}, label, " ", counts[value]));
  }));

  const sort = { key: "difference", direction: -1 };
  let latest = 0;
  let selected = null;
  let table = null;
  let report = null;

  function mark() {
    for (const row of queue.querySelectorAll("tbody tr")) {
      const current = row.dataset.invoice === selected;
      row.classList.toggle("selected", current);
      row.querySelector(".invoice").ariaCurrent = current ? "true" : null;
    }
  }

  function queueRow(invoice) {
    const sub = (text) => el("span", { class: "sub" }, text);
    const row = el("tr", { data: { invoice: invoice.invoice_id } },
      el("td", {}, el("button", { type: "button", class: "invoice" }, invoice.invoice_id), sub(formatDate(invoice.invoice_date))),
      el("td", {}, invoice.supplier, sub([invoice.types.map((t) => SHORT_TYPES[t]).join(", "), invoice.supplier_note && " ", invoice.supplier_note && el("span", { class: "has-note" }, "Has note")])),
      el("td", { class: "number" }, el("strong", {}, formatPounds(invoice.difference)), sub(rowStatus(invoice))));
    row.addEventListener("click", () => select(invoice.invoice_id));
    return row;
  }

  const columns = [
    { key: "date", label: "Invoice", class: "c-invoice", first: -1, value: (i) => i.invoice_date },
    { key: "supplier", label: "Supplier", value: (i) => i.supplier },
    { key: "difference", label: "Difference", class: "number c-difference", first: -1, value: (i) => Math.abs(pence(i.difference)) },
  ];

  // Up and Down move between invoices. With the sheet alongside, it follows.
  queue.addEventListener("keydown", (event) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    const buttons = [...queue.querySelectorAll(".invoice")];
    const target = buttons[buttons.indexOf(event.target) + step];
    if (!step || !event.target.classList.contains("invoice")) return;
    event.preventDefault();
    target?.focus();
    if (target && document.getElementById("sheet").offsetWidth) target.click();
  });

  // With `follow`, the sheet moves to the first match if its invoice is no longer listed.
  async function load({ follow = false } = {}) {
    if (!form.reportValidity()) return;
    const request = ++latest;
    const { supplier_id: supplier, status } = form.elements;
    const query = { status: ["credited", "all"].includes(status.value) ? status.value : "outstanding" };
    if (supplier.value) query.supplier_id = supplier.value;
    queue.setAttribute("aria-busy", "true");
    if (!table) queue.replaceChildren(skeleton(10));
    try {
      const found = await getDiscrepancies(query);
      if (request !== latest) return; // A newer filter change has already been sent.
      report = found;
      draw();
    } catch (error) {
      if (request !== latest) return;
      table = null;
      report = null;
      summary.textContent = "The invoices could not be loaded.";
      queue.replaceChildren(errorView(error, () => load({ follow })));
    }
    queue.setAttribute("aria-busy", "false");
    onChange({ follow: follow && Boolean(report) });
  }

  function draw() {
    const { type, more_than_gbp: minimum, status } = Object.fromEntries(new FormData(form));
    const everything = groupByInvoice(report.items);
    const isChased = (i) => Boolean(chasedOn(i.invoice_id, i.difference));
    const chasedCount = everything.filter(isChased).length;
    // Size and problem are applied to whole invoices, so a row always shows its full difference.
    const all = everything
      .filter((i) => (status === "to_chase" ? !isChased(i) : status !== "chased" || isChased(i)))
      .filter((i) => !minimum || Math.abs(pence(i.difference)) > Math.round(Number(minimum) * 100));
    const shown = all.filter((i) => !type || i.types.includes(type));
    for (const [value, node] of Object.entries(counts)) {
      node.textContent = value ? all.filter((i) => i.types.includes(value)).length : all.length;
    }
    summary.replaceChildren(...(shown.length
      ? [el("strong", {}, formatPounds(sumPounds(shown.flatMap((i) => i.affected)))),
          ` affected on ${plural(shown.length, `${STATUS_WORDS[status] ?? ""}invoice`)}, before VAT.`,
        status === "to_chase" && chasedCount > 0 && ` ${chasedCount} chased.`].filter(Boolean)
      : ["No invoices match these filters."]));
    table = shown.length
      ? sortableTable({ label: "Invoices with discrepancies", columns, rows: shown, sort, rowView: queueRow, onSort: () => { mark(); onChange(); } })
      : null;
    queue.replaceChildren(table?.node ?? el("div", { class: "empty" },
      el("p", {}, status === "to_chase" && chasedCount === everything.length && chasedCount > 0
        ? "Every invoice in this selection has been chased. Set Status to Chased to see them."
        : "Nothing to resolve in this selection."),
      el("button", { type: "button", class: "button", on: { click: reset } }, "Clear filters")));
    mark();
  }

  function reset() {
    form.reset();
    return load({ follow: true });
  }

  let timer;
  form.addEventListener("input", (event) => {
    clearTimeout(timer);
    timer = setTimeout(() => load({ follow: true }), event.target.type === "number" ? 250 : 0);
  });
  form.addEventListener("submit", (event) => event.preventDefault());

  return {
    load,
    // The marks changed, the records did not.
    refresh() {
      if (report) draw();
      onChange();
    },
    order: () => table?.order().map((i) => i.invoice_id) ?? [],
    setSelected(id) {
      selected = id;
      mark();
      queue.querySelector("tr.selected")?.scrollIntoView({ block: "nearest" });
    },
    focusSelected: () => queue.querySelector("tr.selected .invoice")?.focus(),
    showSupplier(supplierId) {
      form.reset();
      form.elements.supplier_id.value = supplierId;
      form.elements.status.value = "outstanding";
      return load();
    },
  };
}
