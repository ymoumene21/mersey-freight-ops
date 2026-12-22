import { sendChat } from "./api.js";
import { SHORT_TYPES, TYPE_LABELS, el, formatDate, formatPounds, invoiceLink, pence, plural, sumPounds, table, withRecords } from "./dom.js";
import { groupByInvoice } from "./invoices.js";

const HISTORY_LIMIT = 12;
const PREVIEW_ROWS = 6;

// --- Answer text: paragraphs, "- " bullets and **bold**, built as DOM nodes ----------------------

function inline(text) {
  return text.split(/(\*\*[^*]+\*\*)/).filter(Boolean).flatMap((part) =>
    part.startsWith("**") && part.endsWith("**") && part.length > 4 ? el("strong", {}, withRecords(part.slice(2, -2), { link: true })) : withRecords(part, { link: true }));
}

function answerNodes(text) {
  const nodes = [];
  for (const line of text.split("\n").map((l) => l.trim()).filter(Boolean)) {
    const bullet = line.match(/^[-*•]\s+(.*)/);
    if (!bullet) {
      nodes.push(el("p", {}, inline(line)));
      continue;
    }
    if (nodes.at(-1)?.tagName !== "UL") nodes.push(el("ul"));
    nodes.at(-1).append(el("li", {}, inline(bullet[1])));
  }
  return nodes;
}

// --- Structured tool results ---------------------------------------------------------------------

const capitalise = (text) => text.charAt(0).toUpperCase() + text.slice(1);

function labelFor(key) {
  return capitalise(key.replace(/_gbp$/, "").replace(/_id$/, "").replaceAll("_", " ").replace("percentage", "%"));
}

function cellValue(key, value) {
  if (value === null) return "None";
  if (Array.isArray(value)) return value.join("; ") || "None";
  if (key.endsWith("_gbp")) return formatPounds(value);
  if (key.endsWith("_date")) return formatDate(value);
  if (key.endsWith("_percentage")) return `${value}%`;
  return TYPE_LABELS[value] ?? String(value);
}

function limitedTable(columns, rows, noun, note = null) {
  const result = el("div", { class: "result" });
  const more = el("button", { type: "button", class: "link more", on: { click: () => {
    result.replaceChildren(table(columns, rows), ...(note ? [note] : []));
    result.querySelector("tbody button")?.focus({ preventScroll: true });
  } } }, `Show all ${plural(rows.length, noun)}`);
  const cut = rows.length > PREVIEW_ROWS;
  result.append(table(columns, rows.slice(0, PREVIEW_ROWS)), ...(cut ? [more] : []), ...(note ? [note] : []));
  return result;
}

const discrepancyColumns = [
  { label: "Invoice", cell: (d) => [
    invoiceLink(d.invoice_id),
    el("span", { class: "sub" }, d.supplier)] },
  { label: "Problem", cell: (d) => d.types.map((type) => SHORT_TYPES[type]).join(", ") },
  // Always the whole invoice, as in the queue. If the search met only part of it, say how much.
  { label: "Difference", numeric: true, cell: (d) => [
    formatPounds(d.invoice_difference_gbp),
    pence(d.difference) !== pence(d.invoice_difference_gbp) && el("span", { class: "sub" }, `${formatPounds(d.difference)} matches`)] },
];

function draftLink({ subject, supplier, invoice_ids: ids }) {
  return el("div", { class: "result draft" },
    el("p", {}, withRecords(subject), el("span", { class: "sub" }, `To ${supplier}. Not sent.`)),
    el("button", {
      type: "button", class: "button",
      on: { click: () => document.dispatchEvent(new CustomEvent("open-draft", { detail: ids })) },
    }, "Review draft"));
}

function resultView({ name, ok, result }) {
  if (!ok) return null;
  if (name === "draft_supplier_email") return draftLink(result);
  if (name === "find_invoice_discrepancies") {
    if (!result.items.length) return null;
    const note = result.truncated
      ? el("p", { class: "sub" }, `From the first ${result.returned_count} of ${result.matched_count} discrepancies found.`)
      : null;
    return limitedTable(discrepancyColumns, groupByInvoice(result.items), "invoice", note);
  }
  if (!result.rows.length) return null;
  const keys = Object.keys(result.rows[0]).filter((key) => !["supplier_id", "average_days_late_when_late", "delivery_id"].includes(key));
  const columns = keys.map((key) => ({
    label: labelFor(key),
    numeric: key.endsWith("_gbp") || key.endsWith("_percentage") || typeof result.rows[0][key] === "number",
    cell: (row) => cellValue(key, row[key]),
  }));
  return limitedTable(columns, result.rows, "row");
}

// The headline figures of a result. Rows and drafts are shown separately, above the trace.
function figures({ name, ok, result }) {
  if (!ok || name === "draft_supplier_email") return null;
  const { items, ...totals } = result;
  const entries = Object.entries(name === "query_operations" ? result.summary : totals);
  return el("dl", { class: "figures" }, entries.flatMap(([key, value]) =>
    [el("dt", {}, labelFor(key)), el("dd", {}, cellValue(key, value))]));
}

function toolTrace(calls) {
  if (!calls.length) return el("p", { class: "reply-meta" }, "No tools used.");
  const names = [...new Set(calls.map((c) => c.name))].join(", ");
  return el("details", { class: "tools" },
    el("summary", {}, `${calls.length === 1 ? "Tool used" : `${calls.length} tool calls`}: ${names}`),
    el("ol", {}, calls.map((call) => {
      const given = Object.fromEntries(Object.entries(call.input).filter(([, value]) => value !== null));
      return el("li", {},
        el("div", {}, el("span", { class: "name" }, call.name), " ",
          el("span", { class: `tag ${call.ok ? "good" : "bad"}` }, call.ok ? "Succeeded" : "Failed"),
          ` ${call.duration_ms} ms`),
        el("code", {}, JSON.stringify(given)),
        call.error ? el("p", {}, call.error) : null,
        figures(call));
    })));
}

function replyView(reply) {
  // Every draft is shown. Otherwise the last result with rows is the one that answers the question.
  const drafts = reply.tool_calls.filter((call) => call.ok && call.name === "draft_supplier_email");
  const views = drafts.length ? drafts.map(resultView) : reply.tool_calls.map(resultView).filter(Boolean).slice(-1);
  const live = reply.mode === "live";
  return el("article", { class: "message assistant-reply" },
    el("div", { class: "answer" }, answerNodes(reply.answer)),
    reply.unverified.length
      ? el("p", { class: "caution" }, `Check before relying on this: ${reply.unverified.join(", ")} did not come from this reply's tool results.`)
      : null,
    views,
    toolTrace(reply.tool_calls),
    el("p", { class: "reply-meta" },
      el("span", { class: `source ${live ? "live" : "demo"}` }, live ? "Live AI" : "Demonstration"),
      live
        ? `${reply.model}, ${(reply.input_tokens + reply.output_tokens).toLocaleString("en-GB")} tokens`
        : "Keyword rules, no AI model"));
}

// --- Conversation --------------------------------------------------------------------------------

export function setUpChat(meta) {
  const form = document.getElementById("chat-form");
  const input = document.getElementById("chat-input");
  const send = document.getElementById("send");
  const messages = document.getElementById("messages");
  const welcome = document.getElementById("welcome");
  const clear = document.getElementById("clear-chat");
  const assistant = document.getElementById("assistant");
  let history = [];
  let busy = false;
  let conversation = 0;

  let question = null;

  // Long replies should be read from their start, so keep the question at the top of the view.
  function show(node) {
    messages.append(node);
    const offset = question.getBoundingClientRect().top - messages.getBoundingClientRect().top;
    messages.scrollTop += offset - 4;
  }

  function setBusy(value) {
    busy = value;
    send.disabled = value;
    for (const button of assistant.querySelectorAll("button[data-ask]")) button.disabled = value;
  }

  async function ask(message, mode = "default") {
    if (busy) return;
    const current = conversation;
    setBusy(true);
    welcome.hidden = true;
    clear.hidden = false;
    question = el("p", { class: "message user" }, message);
    show(question);
    const working = el("p", { class: "working" }, "Checking the records");
    show(working);
    try {
      const reply = await sendChat(message, history.slice(-HISTORY_LIMIT), mode);
      if (current !== conversation) return;
      history.push({ role: "user", content: message }, { role: "assistant", content: reply.answer.slice(0, 8000) });
      working.replaceWith();
      show(replyView(reply));
    } catch (error) {
      if (current !== conversation) return;
      working.replaceWith();
      const retry = (label, retryMode) =>
        el("button", { type: "button", class: "button", data: { ask: "" }, on: { click: () => ask(message, retryMode) } }, label);
      show(el("div", { class: "error", role: "alert" }, error.message,
        el("div", { class: "actions" }, retry("Try again", mode),
          meta.mode === "live" && mode !== "demo" ? retry("Use demonstration mode", "demo") : null)));
    } finally {
      if (current === conversation) setBusy(false);
    }
  }

  const suggestion = (text) =>
    el("li", {}, el("button", { type: "button", data: { ask: "" }, disabled: busy, on: { click: () => ask(text) } }, text));

  // Three questions to start with, about whatever is on screen.
  let invoice = null;
  let view = "invoices";
  function suggest() {
    const general = meta.suggested_questions.filter((q) => /supplier|deliver/i.test(q) && !/email/i.test(q));
    const questions = view === "invoices" && invoice
      ? [`What is wrong with ${invoice.invoice_id}?`,
          `Is ${invoice.supplier} often late?`,
          `Draft one email to ${invoice.supplier} about everything open`]
      : general.slice(0, 3);
    document.getElementById("suggestions").replaceChildren(...questions.map(suggestion));
  }
  document.addEventListener("invoice-shown", ({ detail }) => {
    invoice = detail;
    suggest();
  });
  document.addEventListener("view-shown", ({ detail }) => {
    view = detail;
    suggest();
  });

  const fit = () => {
    input.style.height = "auto";
    input.style.height = `${input.scrollHeight + 2}px`;
  };
  input.addEventListener("input", fit);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const message = input.value.trim();
    if (!message || busy) return;
    input.value = "";
    fit();
    ask(message);
  });
  clear.addEventListener("click", () => {
    conversation += 1;
    history = [];
    messages.replaceChildren(welcome);
    welcome.hidden = false;
    clear.hidden = true;
    setBusy(false);
    input.focus();
  });
}
