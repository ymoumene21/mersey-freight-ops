import { getDashboard, getDiscrepancies } from "./api.js";
import { el, errorView, formatPounds, pence, plural, skeleton, sortableTable, sumPounds } from "./dom.js";
import { groupByInvoice } from "./invoices.js";

export function setUpSuppliers({ showInvoices }) {
  const content = document.getElementById("suppliers-content");
  const summary = document.getElementById("suppliers-summary");
  const sort = { key: "late", direction: -1 };
  let loaded = false;

  function rowView(s) {
    const fill = el("span", { class: "bar-fill" });
    fill.style.width = `${s.late_percentage ?? 0}%`;
    return el("tr", {},
      el("th", { scope: "row" }, s.supplier),
      el("td", { class: "number" }, s.invoices
        ? el("button", { type: "button", class: "link", ariaLabel: `Show ${plural(s.invoices, "open invoice")} from ${s.supplier}`, on: { click: () => showInvoices(s.supplier_id) } }, s.invoices)
        : "0"),
      el("td", { class: "number" }, formatPounds(s.affected)),
      el("td", { class: "number c-deliveries" }, `${s.late_deliveries} of ${s.completed_deliveries}`),
      el("td", { class: "number c-late" }, s.late_percentage === null ? "None yet" : `${s.late_percentage}%`),
      el("td", { class: "c-bar", ariaHidden: "true" }, el("span", { class: "bar-track" }, fill)),
      el("td", { class: "number c-average" }, s.average_days_late_when_late ? plural(Number(s.average_days_late_when_late), "day") : "Never late"));
  }

  const columns = [
    { key: "supplier", label: "Supplier", value: (s) => s.supplier },
    { key: "invoices", label: "Open invoices", class: "number", first: -1, value: (s) => s.invoices },
    { key: "affected", label: "Affected", class: "number", first: -1, value: (s) => pence(s.affected) },
    { key: "deliveries", label: "Late deliveries", class: "number c-deliveries", first: -1, value: (s) => s.late_deliveries },
    { key: "late", label: "Late", class: "number c-late", first: -1, value: (s) => Number(s.late_percentage ?? 0) },
    { label: "Share late", class: "c-bar" },
    { key: "average", label: "Average delay", class: "number c-average", first: -1, value: (s) => Number(s.average_days_late_when_late ?? 0) },
  ];

  async function load() {
    content.setAttribute("aria-busy", "true");
    content.replaceChildren(skeleton(8));
    try {
      const [{ impact, deliveries, overdue_deliveries: overdue, supplier_lateness: rows }, open] =
        await Promise.all([getDashboard(), getDiscrepancies({ status: "outstanding" })]);
      const suppliers = rows.map((row) => {
        const items = open.items.filter((d) => d.supplier_id === row.supplier_id);
        return {
          ...row,
          invoices: groupByInvoice(items).length,
          affected: sumPounds(items.map((d) => d.financial_difference_gbp.replace("-", ""))),
        };
      });
      summary.textContent =
        `${deliveries.late_deliveries} of ${deliveries.completed_deliveries} completed deliveries were late (${deliveries.late_percentage}%). ` +
        `${plural(overdue, "order")} ${overdue === 1 ? "is" : "are"} overdue. ${formatPounds(impact.already_credited_gbp)} has already been credited.`;
      content.replaceChildren(sortableTable({ label: "Suppliers", columns, rows: suppliers, sort, rowView }).node);
      loaded = true;
    } catch (error) {
      summary.textContent = "";
      content.replaceChildren(errorView(error, load));
    }
    content.setAttribute("aria-busy", "false");
  }
  return { show: () => loaded || load() };
}
