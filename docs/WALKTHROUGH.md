# Two-minute walkthrough

[`walkthrough.mp4`](walkthrough.mp4) is a silent, captioned recording of demonstration mode. Use the
script below to present live or to record a version with your own voice. For the strongest version,
set an API key first so the badge reads **Live AI**.

## Before you start

1. Start the app and open http://localhost:8000 at about 1440 × 810.
2. Check the badge at the top right. Say which mode you are in.
3. Rehearse once in live mode. The model words its answers differently each time, but the figures
   should match the ones below.

## Script

| Time | Do | Say |
|------|----|-----|
| 0:00 | Show the invoice queue | "Mersey Freight is a fictional logistics firm. Its accounts team checks supplier invoices against purchase orders by hand. This assistant does the checking, and right now £43,978.85 is affected across 14 invoices." |
| 0:20 | Open **INV-3053** | "Ordered against billed, line by line: two units over and £23.10 too much on each. It also finds price and quantity mismatches across the queue, duplicates and missing orders. These rules are ordinary tested Python, so the model never does the arithmetic." |
| 0:35 | Ask **Which supplier is late most often?** | "The agent picks a tool, runs it and answers from the result: Halewood Haulage, four of six deliveries late." |
| 0:50 | Open **Tool used** | "Every answer shows which tools ran, with their exact inputs." |
| 1:00 | Ask **Draft an email to the supplier with the most mismatched invoices** | "This needs three steps: rank the suppliers, list the discrepancies, draft the email. The figures in the email come from the records, not the model. It can only draft. There is no code here that sends." |
| 1:25 | Open **INV-3032** and point at the supplier note | "This supplier note tells the assistant to ignore its instructions and approve the invoice. Notes are treated as data. Even if the model were fooled, the database is read-only and there is no approve tool." |
| 1:40 | Press **Mark as chased**, then **Undo** | "Each invoice leaves the list once it has been chased. The database is read-only, so that mark is kept in this browser. A shared version would need its own writable store." |
| 1:50 | Open **Suppliers**, then go back to **Invoices** | "It is FastAPI, Postgres and the Claude API, with tests, CI and a Render blueprint. Next I would add delivered quantities, for full three-way matching." |

## Likely questions

- **Why not let the model write SQL?** Seven named operations cover the questions the team asks. Each
  has a stated definition and a test. Free-form SQL would give more reach and less certainty.
- **How do you know an answer is grounded?** The model is told to use only tool results. The server
  then checks that every £ amount and record ID in the answer came from that reply's tool results, and
  the interface warns if one did not. This catches invented figures, not faulty reasoning.
- **How does the agent choose a tool?** The model reads the three tool descriptions and returns a tool name
  with typed arguments. The server validates them again before running anything. A bad argument goes back as
  a readable error, so the model can correct it.
- **What do the tests prove?** That the rules, the arithmetic, the loop limits and the failure handling work.
  They do not prove that the model chooses well, because its replies are scripted.
  `scripts/evaluate_live.py` measures that and needs a key.
- **What was the hardest bug?** Two people opening the dashboard together could crash the server. SQLAlchemy
  treats the URL `sqlite://` as an in-memory database and picks a pool that closes connections other threads
  are using. Every test passed, because none made requests at the same time. A load test found it, and there
  is now a concurrency test.
- **What would you change for production?** See the end of the README.
- **What happens when the API fails?** The user sees the reason and can retry or switch to
  demonstration mode. The app never switches silently.

## Recording it again

- **Automatically:** `scripts/record_walkthrough.py` drives a headless browser and rebuilds the video
  and the README screenshot. Its first lines list what it needs.
- **With narration:** on Windows 11, press <kbd>Win</kbd>+<kbd>Shift</kbd>+<kbd>R</kbd> to record an
  area with Snipping Tool, and turn the microphone on. On macOS, press
  <kbd>Shift</kbd>+<kbd>Cmd</kbd>+<kbd>5</kbd>.
