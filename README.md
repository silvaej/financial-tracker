# Vantage <sup>beta</sup>

A personal "ledger" budgeting tool — model how income actually moves through your real accounts, not just where it ends up.

Most budgeting apps show you one running balance. Vantage models the workflow separately: income arrives on a recurring **payout** (e.g. "the 15th"), lands in one **channel** (a bank account, e-wallet, or credit card), gets routed onward via explicit **transfers**, and pays **expenses** along the way. Every payout gets its own board on the **Cash Flow** page, with a computed balance per channel — because your channels and routing are yours to define, there's no fixed diagram to fit into.

## Screenshots

<img src="docs/screenshot-overview.jpg" alt="Vantage Overview page — net worth summary, upcoming expenses, goals, and credit utilization" width="800">

<img src="docs/screenshot-expenses.jpg" alt="Vantage Expenses page — channels, payouts, and recurring bills" width="800">

## What's inside

- **Channels** — the accounts money actually moves through, each optionally carrying an uploaded QR code for quick payment/transfer
- **Payouts** — recurring pay dates (e.g. "the 15th"), each with its own income amount and receiving channel; every real occurrence lands on a specific date
- **Cash Flow** — one board per payout, shown a month at a time, combining its income, transfers, expenses and goal funding per channel; balances carry from one board to the next
- **Transfers** — explicit, per-payout moves of money from one channel to another
- **Expenses** — recurring bills tied to a channel, with due-day tracking, categories, and a paid/unpaid toggle that resets automatically each month; plus a separate **one-time expenses** list for non-recurring spends that shows this month's entries (and any dated later), so each month starts empty while older ones are kept
- **Goals, Credit, Assets** — savings targets funded incrementally per payout, credit line utilization, and a simple asset list feeding an overall net-worth figure on Overview
- **Calendar** — a monthly view of upcoming bill due-dates and payout dates
- **Phone layout** — the same app on a small screen, with a bottom tab bar, card lists and add/edit sheets

Sign-in is Google/GitHub OAuth only — no passwords. Multi-tenant: every user's data is fully isolated from every other user's. CSV export covers channels, payout templates, expenses, one-time expenses and transfers (not goals, credit lines, assets or categories), at `/export/channels.csv`, `/export/payout-templates.csv`, `/export/expenses.csv`, `/export/one-time-expenses.csv` and `/export/transfers.csv` while signed in; there is no button for it in the app yet. A self-service "reset all my data" action lives on `/account`.

## Status

Pre-1.0 (`0.5.0-beta`). Actively developed; expect schema and UI changes between releases.

## Quickstart

```
docker compose up --build
```

In a second terminal, run Compose's file-sync watcher so edits to `app/`/`alembic/` actually reach the containers:

```
docker compose watch
```

Both are needed for local dev on Windows/Mac. This installs dependencies, builds the CSS, runs migrations, and seeds sample data into an empty database. The app is served at [http://localhost:8000](http://localhost:8000).

You'll need OAuth app credentials (Google and/or GitHub) for login to work locally — see `.env.example`.

## Stack

FastAPI rendering server-side HTML via Jinja2, progressively enhanced with HTMX — no client-side JS framework (a few vanilla JS files), and no JSON API apart from the Cash Flow canvas. PostgreSQL via SQLAlchemy 2.0, Alembic for migrations. Tailwind CSS (standalone CLI, no Node/npm). Poetry for dependency management. Docker Compose for local dev, Vercel for deployment.

## Contributing

[`CLAUDE.md`](CLAUDE.md) is the full reference — architecture, every command (lint/type-check/test), branching and CI/deployment conventions, and the reasoning behind the less obvious parts of the codebase. Start there for anything beyond running the app locally.
