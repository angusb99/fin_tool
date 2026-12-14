# fin_tool

A private, local personal-finance planner. Import CSV exports from your bank, categorise transactions (automatically, plus by hand), build budget plans, and track balances, cash flow and budgets on a dashboard at whatever time scale suits you.

Everything runs on your machine: data lives in a SQLite file in `instance/` (gitignored), the server listens only on `127.0.0.1`, and there are no external requests unless you opt in to [AI category suggestions](#ai-category-suggestions-optional).

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m fin_tool serve          # http://127.0.0.1:5050
```

Then open **Import**, choose your bank's CSV, check the preview and import. The app takes you to **Review** to categorise whatever the rules didn't recognise.

Command-line alternatives:

```bash
.venv/bin/python -m fin_tool import Data/Transactions.csv --account Everyday
.venv/bin/python -m fin_tool recategorise
```

Set `FIN_TOOL_DB=/path/to/file.db` to use a different database file.

### Docker

```bash
docker compose up -d --build                # http://127.0.0.1:5050
docker compose exec fin_tool python -m fin_tool import Data/Transactions.csv --account Everyday
docker compose down
```

`instance/` is mounted into the container, so the database, secret key and uploads stay on your machine and survive rebuilds. The same files work whether you run the app with Docker or directly. `Data/` is mounted read-only for command-line imports. The port is published on `127.0.0.1` only.

## Features

| Area | What it does |
|---|---|
| **Import** | Auto-detects columns (signed Amount *or* Credit/Debit, optional Balance, with or without a header row), date format (DD/MM/YYYY preferred), file order, and sign conventions. You get a preview before saving, and you can override the column mapping. Re-importing overlapping exports skips duplicates. Any import can be undone. |
| **Categorisation** | Each description is cleaned to a merchant name (`SQ *CIBI - Visa Purchase - Receipt…` → `CIBI`). Precedence: **your manual choice** (never overwritten) → **your rules** (priority ≥ 50) → **learned** (the category you've picked before for that merchant) → **built-in rules** for common Australian merchants. Changing one transaction teaches every other transaction from that merchant, and it offers to create a rule. |
| **Review** | Uncategorised transactions grouped by merchant, so you categorise each merchant once, optionally as a rule. |
| **Rules** | Contains / starts with / exact / regex, on the full description or the cleaned merchant, money in/out only, priority. A live tester shows what a rule would match before you save it. |
| **Budgets** | Multiple plans (one active). Each category has its own cadence (weekly groceries, monthly rent, yearly insurance), pro-rated to whatever period you view. Shows a pace marker, on-track / ahead-of-pace / over status, unbudgeted spending, expected income, and history against the budget line. Can suggest amounts from your last 3 months. |
| **Dashboard** | Balance over time per account (from the bank's running balance), income vs spending per period, spending by category (click to drill in), top merchants and current budget status. Compared with the previous equal-length period when there's enough history. |
| **Time scale** | Weekly, fortnightly, monthly, quarterly or yearly; this period, last 3/6/12/24, all time or a custom range; step back and forward. Settings cover week start day, fortnight anchor (payday), month start day (e.g. 15th for pay-cycle months) and year start (July = Australian financial year, labelled FY27). |
| **Transactions** | Search and filter by account, category, type, who categorised it, date, merchant, import or rule. Inline and bulk re-categorisation, and CSV export. |

### AI category suggestions (optional)

Under **Settings → AI category suggestions**, choose **Claude (Anthropic)** or **OpenAI** and add that provider's API key. You can also set `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` before starting the app; a key saved in Settings takes precedence. The **Review** page then gets a **Suggest with AI** button: the model proposes a category, a confidence level and a short reason for each uncategorised merchant, pre-filling the form. Nothing is saved until you press **Save** on a row or **Save all AI suggestions**. Saved choices count as your own, so future imports learn from them.

- **What's sent** (only when you press the button): each uncategorised merchant's cleaned name, one sample bank description, transaction count, money in or out, and typical amount, plus your category names. Account names, balances, dates and notes are never sent.
- **Where keys live:** `instance/anthropic_api_key` and `instance/openai_api_key` (file mode 600), not in the database.
- **Claude:** Opus 5.5 by default; Sonnet 5.5 or Haiku 5.5 are cheaper choices.
- **OpenAI:** the model is free text (default `gpt-5-mini`); use any model your account has that supports structured (JSON schema) outputs. The optional **Base URL** points the OpenAI client at any OpenAI-compatible server instead, for example a local model server (`http://localhost:11434/v1`), which may need no key and keeps everything on your machine. From Docker, use `http://host.docker.internal:…` to reach a server on your Mac.
- Up to 300 merchants are sent per click, 60 per request. Usage is billed to your account with the provider.

Categories have a type: **spending**, **income** or **transfer**. Transfers (internal transfers, credit-card repayments, savings) are excluded from income and spending totals, so moving money between your own accounts doesn't look like spending. Uncategorised money out counts as spending until you sort it.

## Development

```bash
.venv/bin/pip install -r requirements-dev.txt   # adds pytest
.venv/bin/python -m pytest -q
```

```
fin_tool/
  importer.py     CSV detection, parsing, ordering, de-duplication
  categorise.py   merchant cleaning, rules engine, learning from manual choices
  periods.py      week/fortnight/month/quarter/year maths, ranges, labels
  reports.py      totals, cash flow, category/merchant breakdowns, balances
  budgets.py      pro-rating, budget status, history, suggestions
  seed.py         default categories and built-in rules
  llm.py          optional AI suggestions (Claude or OpenAI) for uncategorised merchants
  web.py          Flask routes;  templates/ + static/ (dependency-free SVG charts)
tests/            pytest suite using synthetic CSV fixtures
```

Python 3.9+ and Flask are the only runtime requirements, plus the `anthropic` and `openai` SDKs for the optional AI suggestions. Charts are hand-rolled SVG with no CDN, so the app works fully offline.
