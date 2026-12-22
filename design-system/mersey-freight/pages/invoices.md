# Invoices workspace: overrides

These rules override `MASTER.md`, which `ui-ux-pro-max` generated for "invoice reconciliation
accounts payable" at density 9, variance 3, motion 2. Anything not listed here follows it.

## Kept from the master

App shell with a filterable table and a detail panel, navy `#1E3A5F` primary, neutral greys, slate
text, the dense spacing scale, one primary action per view, no emoji, no decorative effects.

## Overrides

| Master says | Here | Why |
|---|---|---|
| Poppins and Open Sans | Instrument Sans, self-hosted, 400 and 700 | One face with tabular figures. The content policy blocks font CDNs |
| Green `#059669` button | Navy button | Green would suggest an approval. The app only drafts |
| `#DC2626` for errors | `#B42318` | Needs 4.5:1 on the tinted cell behind it |
| 8 to 16px corners, shadows, hover lift | 3px corners, 1px rules, no shadows | Panes are parts of one workspace, not cards |
| 12px 24px button padding | 32px high, 44px for touch | Matches the row height |
| 1200px maximum width | Full width, letter limited to 72 characters | Queue, invoice and assistant sit side by side |
| Scroll reveal | None. 150ms colour change on interaction | Data should be readable at once |

## Layout

- From 1200px: queue, selected invoice, assistant.
- From 768px: queue and invoice. The assistant is a modal drawer.
- Below 768px: one pane at a time, with a way back that keeps the scroll position.

## Rules

- One queue row per invoice, even when it has several problems.
- Red marks the figure that is wrong, always with words beside it ("3 over", "+£23.10"). On a
  duplicate that is the quantity billed again. With no order, it is the amount and the order field.
- What is wrong is the heading: 20px bold, with the amount first. The invoice number sits above it.
- The queue shows a status only when it matters: approved, credited, chased, or "Paid, recover".
- Copy email and Mark as chased stay at the bottom of the invoice, in reach at any scroll position.
- One draft on screen. The assistant links to it and never shows a second copy.
- The assistant shows an invoice's whole difference, the same figure as the queue.
- Three suggested questions, about the invoice that is open. None once a conversation starts.
- The invoice total, less what the order supports, equals the difference, shown as a sum.
- Every selection has its own address, such as `#/INV-3032`.
- Text written by a supplier is labelled as unverified.
