# Mersey Freight AI Ops Assistant

An AI operations assistant for a fictional logistics company. It finds supplier invoices that
disagree with their purchase orders, answers plain-English questions about suppliers and deliveries,
and drafts the emails needed to put things right.

The model chooses which tools to run. Tested Python code does the matching and the arithmetic.

![Invoice queue, the selected invoice reconciled line by line against its order, and the assistant](docs/screenshot.png)

**[Live demo](https://mersey-freight-ops.onrender.com)**: runs in demonstration mode, with no AI model connected. It
sleeps when idle, so the first visit can take about a minute.

**[Two-minute video](docs/walkthrough.mp4)** (silent, captioned, recorded in demonstration mode) ·
[Walkthrough script](docs/WALKTHROUGH.md) · [Data and matching rules](docs/DATA.md)

## The problem

Suppliers sometimes bill the wrong price or quantity, send an invoice twice, or quote an order that
does not exist. Checking by hand is slow, and mistakes get paid. In the sample data, 14 of 53
invoices have an open problem, affecting £43,978.85.

## Features

- **Invoice matching** for price mismatches, quantity mismatches, duplicates and missing purchase
  orders. It handles part invoices, retyped references, corrected invoices after a credit, and
  several problems on one line.
- **Line-by-line reconciliation.** Each invoice is laid out against its order: ordered, already billed,
  billed, both prices, and the sum that gives the difference. Every selection has its own address.
- **An agent with three tools** that can chain them. "Email the supplier with the most mismatched
  invoices" takes three steps.
- **Answers you can check.** Each reply shows the tools it used, their inputs and the headline results.
  The server flags any £ amount or record ID that did not come from that reply's tool results.
- **Draft-only emails** built from verified records. One email can cover several of a supplier's
  invoices.
- **A list that gets shorter.** Mark an invoice as chased and the next one opens. The database is
  read-only, so these marks are kept in your browser and are not shared with a team. If an invoice's
  figures change, it comes back.
- **A demonstration mode** that needs no API key and is labelled everywhere it appears.

## Quick start

You need Python 3.14 (3.13 also satisfies the project's minimum, but is not tested).

```bash
python -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:create_app --factory
```

Open http://localhost:8000. The database is created and seeded on first start. API documentation is
at `/docs`.

To use the live agent, copy `.env.example` to `.env`, set `ANTHROPIC_API_KEY`, and restart. To sign in
without a key, run `ant auth login`
([install the CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)) and set
`AGENT_MODE=live`.

### With Docker and Postgres

```bash
docker compose up --build
```

This starts Postgres, creates the data and a read-only login, then starts the app at
http://localhost:8000. It uses the key in `.env` if there is one. To use your own Postgres server, set
the two database addresses in `.env` and run `python -m app.db.postgres` once. Windows on ARM needs
Docker for Postgres, because the driver has no build for it.

### Environment variables

All are optional.

| Variable | Default | Purpose |
|----------|---------|---------|
| `ANTHROPIC_API_KEY` | none | Turns on live mode |
| `AGENT_MODE` | `auto` | `auto` is live when a key is set, otherwise demo. `live` or `demo` forces one. |
| `ANTHROPIC_MODEL` | `claude-opus-5-6` | Claude model. This default needs an organisation with 30-day data retention. |
| `LIVE_REQUESTS_PER_HOUR` | `60` | Cap on live chat requests, to limit cost |
| `DATABASE_URL` | none | Postgres, using the read-only login. Without it the app uses SQLite. |
| `DATABASE_OWNER_URL` | none | Only for the setup command. The app never needs it. |
| `DATABASE_PATH` | `data/mersey_freight.db` | SQLite file |

## Architecture

```mermaid
flowchart LR
    UI["Dashboard<br/>HTML, CSS, JavaScript"] --> API["API routes<br/>app/api"]
    API -->|live mode| Live["Agent loop<br/>app/agent/live.py"]
    API -->|demo mode| Demo["Keyword rules<br/>app/agent/demo.py"]
    Live <-->|tool use| Claude["Claude API"]
    Live --> Tools["Three validated tools<br/>app/agent/tools.py"]
    Demo --> Tools
    API --> Services
    Tools --> Services["Business logic<br/>app/services"]
    Services -->|read-only| DB[("Postgres or SQLite")]
    Seed["Seed data<br/>app/db/seed.py"] -->|at setup| DB
```

```
app/
  api/routes.py       HTTP endpoints
  agent/              tools, live loop, demo path, grounding check
  services/           matching, reconciliation, analytics, emails: no LLM, no web framework
  db/                 schema, read-only connection, synthetic data
  static/             interface: plain HTML, CSS and JavaScript, self-hosted font
  main.py             application factory, errors, security headers
tests/                automated tests, no paid API calls
design-system/        colours, type and layout rules for the interface
docs/                 data reference, walkthrough script, video
scripts/              live model evaluation, browser checks, walkthrough recorder
Dockerfile            the app as a container
compose.yaml          the app with Postgres
render.yaml           Render blueprint
```

### How the agent works

1. The question goes to Claude with three tool definitions.
2. Claude picks tools and arguments. The server validates the arguments, runs the tools and returns
   the results, including any errors, so Claude can correct itself.
3. This repeats for at most six model calls, twelve tool calls and about two minutes. The sixth call may
   not use tools, so it has to answer.
4. The server checks the £ amounts and record IDs in the answer against this reply's tool results.
   Figures from the question or from earlier replies do not count, so a mistake cannot become trusted
   by being repeated.

### Tools

| Tool | What it does |
|------|--------------|
| `find_invoice_discrepancies` | Lists discrepancies with expected and actual values and the financial difference. Filters by supplier, invoice, type, amount and status. |
| `query_operations` | Runs one of seven fixed analyses: supplier lateness, delivery performance, overdue deliveries, discrepancy impact, supplier discrepancy ranking, supplier spend, invoice details. Each result includes its definition. |
| `draft_supplier_email` | Drafts one email about open discrepancies on a supplier's invoices. Refuses if there is nothing to raise. |

## Example questions

These are the answers for the sample data. Live answers vary in wording, not in figures.

| Question | Answer |
|----------|--------|
| Which supplier is late most often? | Halewood Haulage Partners, 4 of 6 deliveries (66.7%) |
| How much money is affected by invoice discrepancies? | £43,978.85 on 14 invoices, plus £10,438.75 already credited |
| Which supplier has the most mismatched invoices? | Halewood Haulage Partners, 4 invoices |
| Show outstanding discrepancies above £500 | 9 discrepancies on 8 invoices, £42,479.98 |
| What percentage of deliveries were late? | 28.3%, 13 of 46 completed deliveries |

An email draft for INV-3032:

> **Subject:** Invoice query: INV-3032 (PO-2022)
>
> Dear Mark Riley,
>
> We have checked the following Halewood Haulage Partners invoice against our purchase orders and need
> your help to resolve what we found.
>
> Your invoice 04/2022 (our ref INV-3032), dated 16 September 2026, purchase order PO-2022:
> - Liverpool to Leeds trunk run: billed 3 more than PO-2022 allows. Expected 40 units, billed 43 units
>   (overcharge of £1,155.00).
>
> Please issue a credit note for the overcharge, or send evidence that we agreed the change.
>
> The amounts above exclude VAT. Please reply within five working days.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
ruff check . && ruff format --check . && mypy app
```

The suite runs on SQLite by default. Set `TEST_POSTGRES_OWNER_URL` to a throwaway server to run it on
Postgres, with extra tests for setup and permissions. CI does both.

The tests cover matching, money, lateness, query safety, tools, the agent loop, email drafting, the
API and error handling. Agent tests use the real Anthropic SDK over a scripted HTTP transport, so
they check the actual requests without calling the service.

`scripts/check_ui.py` drives the interface in a real browser: filters, reconciliation, copying a draft, chasing,
loading and error states, keyboard use, and layout at seven widths. It is separate from the test suite
because it needs a browser and Playwright. Its first lines say how to run it.

Because the model's replies are scripted, those tests prove that the loop, the limits and the checks
work. They cannot prove that the model chooses well. That needs the real model:

```bash
python -m scripts.evaluate_live    # needs a key, makes paid API calls
```

It asks 30 questions, including a prompt injection and an invoice that does not exist, and checks the
key facts, the tools used and which invoices were drafted. The pass mark is 90%. Twelve questions are
held out: they are scored but never used to adjust the prompt. The automated tests check the answer key
against the data. **It has not yet been run against the real
API,** because this project was built without a key.

CI runs all of this on every push and pull request. It also validates `render.yaml`, audits
dependencies, and starts the app with the Render commands.

To change a dependency, edit `requirements.in` or `requirements-dev.in`, then recompile:

```bash
uv pip compile --universal --python-version 3.14 requirements.in -o requirements.txt
uv pip compile --universal --python-version 3.14 requirements-dev.in -c requirements.txt -o requirements-dev.txt
```

## Deploying to Render

1. Push this repository to GitHub.
2. In the [Render dashboard](https://dashboard.render.com), choose **New > Blueprint** and select it.
3. Enter an `ANTHROPIC_API_KEY`, or leave it blank for demonstration mode.
4. When the deploy finishes, check that `/healthz` returns `{"status":"ok"}`.

The blueprint uses the free plan. According to
[Render's documentation](https://render.com/docs/free) (checked December 2026):

- The service sleeps after 15 minutes without traffic and takes about a minute to wake.
- A workspace gets 750 free instance hours a month.
- The filesystem is temporary and free services cannot attach a disk. That is safe here: the app never
  writes user data, and it rebuilds the same database at startup.

**Before you share a public link with a key set,** set a spend limit in the Claude Console. The app has
no login, so anyone with the link can use your hourly allowance.

## Security

- **Read-only data.** On Postgres the app signs in with a login that may only read, and it refuses to
  start with one that can write. SQLite is opened with `mode=ro`. Either way a write fails in the
  database itself. Setup refuses to replace a database that the app did not create.
- **No free-form SQL.** The model picks a named operation. Its arguments are validated and bound as
  parameters.
- **Prompt injection.** Supplier text is untrusted. The sample data includes a note telling the
  assistant to approve an invoice. The prompt says to ignore such text. The stronger protection is that
  no tool can approve, pay or send anything.
- **No HTML injection.** The interface inserts all text as text, and a content security policy blocks
  inline scripts.
- **Secrets** come from the environment. API error details are logged, not shown to users.
- **Cost.** Message length, history, tool calls, model calls, time per reply and live requests per hour are
  all capped.

## Design decisions

- **Code decides, the model explains.** Whether an invoice is wrong is a rule, not an opinion. The
  same input always gives the same result, and it can be tested.
- **A hand-written agent loop** instead of a framework. It is about 100 lines, and the limits, tool
  record and error handling are all visible.
- **Emails come from a template.** The model chooses which invoices to raise but cannot alter an
  amount. The cost is less varied wording.
- **Demonstration mode is keyword matching** and says so. It runs the same tools, so its figures are
  real. It ignores earlier messages, and it declines wording it cannot apply, such as "least", "below
  £500" or "in August", instead of answering a different question.
- **No silent fallback.** If the live model fails, the user sees why and chooses what to do.
- **One connection per request.** A live reply can take a minute, and a small shared pool would leave
  other users waiting for it. The Postgres pool can grow to match the number of request threads.
- **Postgres, with SQLite as the no-setup option.** The same queries and tests run on both. Postgres
  also enforces the links between tables, and separates the owner's login from the app's.
- **Plain JavaScript.** The interface is one page, so it needs no build step.
- **Refusal fallback.** Live requests use the API's server-side `fallbacks` option. If a safety filter
  declines a request by mistake, another Claude model answers, and the reply names the model used.

## Limitations

- Delivered quantities are not recorded, so this compares invoices with orders, not with goods received.
- Amounts exclude VAT and are all in pounds.
- The data is a fixed snapshot. There is no import, no editing and no way to mark an item as resolved.
- The grounding check confirms that figures exist in the data, not that the sentence around them is
  right.
- There is no login, and the hourly limit is held in memory for a single process.
- Conversation history lives in the browser tab and is lost on reload.
- A credited invoice is treated as fully credited. Partial credit notes are not modelled.

## What production would need

- **Real data:** an import from the finance system, goods-received quantities, credit notes and VAT.
- **Access control:** sign-in, roles, and a record of who drafted what.
- **A database server** with migrations. Matching reads every invoice on each request, which is fine for 53
  and not for 500,000. Results would be stored and updated as invoices arrive.
- **Shared limits:** the request cap and spend tracking held outside the process.
- **Measured quality:** a larger evaluation set taken from real questions, run on every prompt or model
  change, plus logged tool calls and token use.

## Credits

The typeface is Instrument Sans, included under the SIL Open Font License (`app/static/fonts/OFL.txt`).
