// Which invoices have been chased. The database is read-only, so this is kept in the browser.
// A mark holds the difference it was made for: if the figures change, the invoice comes back.

const KEY = "mersey-freight.chased";
let marks = read();

function read() {
  try {
    const saved = Object.entries(JSON.parse(localStorage.getItem(KEY)) ?? {});
    return new Map(saved.filter(([, m]) => /^\d{4}-\d\d-\d\d$/.test(m?.date) && typeof m.difference === "string"));
  } catch {
    return new Map(); // Nothing saved, storage blocked, or not our data.
  }
}

// False when the browser refuses. The marks then last until the page is reloaded.
function save() {
  try {
    localStorage.setItem(KEY, JSON.stringify(Object.fromEntries(marks)));
    return true;
  } catch {
    return false;
  }
}

export function chasedOn(id, difference) {
  const mark = marks.get(id);
  return mark?.difference === difference ? mark.date : null;
}

export function markChased(invoices) {
  const date = new Date().toLocaleDateString("en-CA"); // Local date, as 2026-12-22.
  for (const { id, difference } of invoices) marks.set(id, { date, difference });
  return save();
}

export function unmarkChased(ids) {
  for (const id of ids) marks.delete(id);
  return save();
}

// Another tab changed the marks.
export function onOtherTab(callback) {
  addEventListener("storage", (event) => {
    if (event.key !== KEY && event.key !== null) return;
    marks = read();
    callback();
  });
}
