export class ApiError extends Error {
  constructor(message, code) {
    super(message);
    this.code = code;
  }
}

async function request(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new ApiError("The server could not be reached. Check your connection and try again.", "offline");
  }
  const body = await response.json().catch(() => null);
  if (!response.ok || body === null) {
    throw new ApiError(
      body?.error?.message ?? "The server returned an unexpected response. Try again.",
      body?.error?.code ?? "unexpected",
    );
  }
  return body;
}

const post = (path, body) =>
  request(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export const getMeta = () => request("/api/meta");
export const getDashboard = () => request("/api/dashboard");
export const getDiscrepancies = (filters) => request(`/api/discrepancies?${new URLSearchParams(filters)}`);
export const getInvoice = (id) => request(`/api/invoices/${encodeURIComponent(id)}`);
export const draftEmail = (invoiceIds) => post("/api/emails/draft", { invoice_ids: invoiceIds });
export const sendChat = (message, history, mode = "default") => post("/api/chat", { message, history, mode });
