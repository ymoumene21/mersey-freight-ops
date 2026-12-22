// DOM and formatting helpers. Text is always set as text, never as HTML, so nothing from the
// database or the model can inject markup.

export function el(tag, options = {}, ...children) {
  const { class: className, data, on, ...properties } = options;
  const node = document.createElement(tag);
  if (className) node.className = className;
  for (const [name, value] of Object.entries(data ?? {})) node.dataset[name] = value;
  for (const [event, handler] of Object.entries(on ?? {})) node.addEventListener(event, handler);
  Object.assign(node, properties);
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

const pounds = new Intl.NumberFormat("en-GB", { style: "currency", currency: "GBP" });
const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });

// Amounts arrive as exact decimal text. Intl accepts that text directly, so no float is involved.
export const formatPounds = (value) => pounds.format(value).replace("-", "\u2212");
export const signedPounds = (value) => (pence(value) > 0 ? "+" : "") + formatPounds(value);
export const plural = (count, one) => `${count} ${one}${count === 1 ? "" : "s"}`;

// Sums are done in whole pence, so they stay exact.
export const pence = (value) => Number(value.replace(".", ""));
export function sumPounds(values) {
  const total = values.reduce((sum, value) => sum + pence(value), 0);
  const digits = String(Math.abs(total)).padStart(3, "0");
  return `${total < 0 ? "-" : ""}${digits.slice(0, -2)}.${digits.slice(-2)}`;
}

export const formatDate = (value) => day.format(new Date(`${value}T00:00:00Z`));

// Keeps record IDs such as INV-3004 from breaking across lines at the hyphen.
// In answers, invoice IDs also open the invoice.
export const withRecords = (text, { link = false } = {}) =>
  text.split(/((?:INV|PO)-\d+)/).filter(Boolean).map((part) => {
    if (link && /^INV-\d+$/.test(part)) return invoiceLink(part);
    return /^(?:INV|PO)-\d+$/.test(part) ? el("span", { class: "record" }, part) : part;
  });

export const invoiceLink = (id) =>
  el("button", {
    type: "button", class: "link record",
    on: { click: () => document.dispatchEvent(new CustomEvent("open-invoice", { detail: id })) },
  }, id);

export const INVOICE_STATUS = { received: "Received", approved: "Approved", paid: "Paid", credited: "Credited" };
export const SHORT_TYPES = {
  price_mismatch: "Price",
  quantity_mismatch: "Quantity",
  duplicate_invoice: "Duplicate",
  missing_purchase_order: "No order",
};

export const TYPE_LABELS = {
  price_mismatch: "Price mismatch",
  quantity_mismatch: "Quantity mismatch",
  duplicate_invoice: "Duplicate invoice",
  missing_purchase_order: "Missing purchase order",
};

export function table(columns, rows) {
  const cellClass = (column) => (column.numeric ? "number" : "");
  return el("div", { class: "table-wrap" },
    el("table", {},
      el("thead", {}, el("tr", {}, columns.map((c) =>
        el("th", { scope: "col", class: cellClass(c) }, c.label)))),
      el("tbody", {}, rows.map((row) =>
        el("tr", {}, columns.map((c) =>
          el("td", { class: cellClass(c) }, c.cell(row))))))));
}

// A table whose headings sort it. `sort` is updated in place, so it outlives a reload of the rows.
export function sortableTable({ label, columns, rows, sort, rowView, onSort }) {
  const tbody = el("tbody", { role: "rowgroup" });
  const heads = columns.map((column) => {
    if (!column.key) return el("th", { scope: "col", role: "columnheader", class: column.class }, el("span", { class: "visually-hidden" }, column.label));
    const choose = () => {
      sort.direction = sort.key === column.key ? -sort.direction : (column.first ?? 1);
      sort.key = column.key;
      draw();
      onSort?.();
    };
    return el("th", { scope: "col", role: "columnheader", class: column.class, data: { key: column.key } },
      el("button", { type: "button", class: "sort", on: { click: choose } }, column.label));
  });
  let sorted = rows;
  function draw() {
    const { value } = columns.find((c) => c.key === sort.key);
    const compare = (a, b) => (typeof a === "string" ? a.localeCompare(b) : a - b);
    sorted = rows.toSorted((a, b) => sort.direction * compare(value(a), value(b)));
    tbody.replaceChildren(...sorted.map(rowView));
    // Explicit roles, because some widths lay the rows out as a grid and that drops the built-in ones.
    for (const row of tbody.rows) {
      row.role = "row";
      for (const cell of row.cells) cell.role = cell.tagName === "TH" ? "rowheader" : "cell";
    }
    for (const head of heads) {
      head.ariaSort = head.dataset.key === sort.key ? (sort.direction > 0 ? "ascending" : "descending") : null;
    }
  }
  draw();
  return { node: el("table", { role: "table", ariaLabel: label }, el("thead", { role: "rowgroup" }, el("tr", { role: "row" }, heads)), tbody), order: () => sorted };
}

export function errorView(error, retry) {
  return el("div", { class: "error", role: "alert" }, error.message,
    el("div", { class: "actions" }, el("button", { type: "button", class: "button", on: { click: retry } }, "Try again")));
}

// Holds the space while the first load runs, so nothing jumps when it finishes.
export const skeleton = (rows) =>
  el("div", { class: "skeleton" }, el("p", { class: "visually-hidden" }, "Loading"), Array.from({ length: rows }, () => el("span")));
