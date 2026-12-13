# Accounting Book — Computerized Accounting Suite

Accounting Book is the product brand; the accounting book/workspace label is **Accounting Book** unless a business name is configured. It is an in-place update of the supplied Flask accounting project. It keeps the existing HTML5/CSS/Vanilla-JavaScript interface, Flask REST API, accounting calculations and report cycle while adding business onboarding, isolated workspaces, branches, currency conversion and clearer validation errors.

## What it supports

- **Business onboarding:** create an account, name the business, choose country, time zone and reporting/base currency.
- **Multiple businesses/users:** Neon PostgreSQL stores each workspace in a separately validated tenant schema. The public identity registry stores hashed credentials, workspace mapping and roles. A user may create a private business workspace; an owner may add accountants and read-only viewers.
- **Branches in different countries:** each branch has a unique code, country, local currency and time zone. Journal transactions select the branch and are entered in its local currency.
- **FX and consolidation:** each entry retains source/local amounts and the applied exchange rate; the journal line also stores rounded base-currency amounts. Dashboard and consolidated financial statements use the business reporting currency. Reports can be filtered to a branch while still displaying the base currency.
- **Indicative rate suggestions:** the app can request a daily reference rate from ExchangeRate-API's open-access endpoint, displays the provider attribution/update time, and lets the user confirm or override it. If unavailable or unsupported, use the organization's approved rate manually. These indicative rates are not settlement advice; confirm against the accounting policy/source before posting.
- **Automatic dashboard:** quick access to Dashboard, New Transaction, Delete Transactions (safe reversal), Accounts, General Journal, General Ledger, Trial Balance, Stock Management, Trading Account, Profit & Loss Account, and Balance Sheet. Posted entries refresh the accounting summaries and reports automatically.
- **Simplified entry forms:** optional line memo/comment and adjustment notes inputs are removed from the UI; transaction description remains for the accounting record. Existing stored memo/note data and API compatibility are preserved.
- **Perpetual stock:** register SKUs once; stock purchase/sale workflows capture item, quantity, unit price, branch and counter-account. Purchases increase inventory; sales use a moving weighted-average cost to post COGS and reduce inventory. Stock on-hand/value, journal, ledger, trial balance, Trading Account, Profit & Loss, and Balance Sheet update from the posted journal automatically. Negative stock and backdated item movements are rejected to protect valuation.
- **Safe transaction correction:** posted entries are not permanently deleted. The Delete Transactions page posts balanced reversing journals, retains the originals for audit, and reverses linked stock movements in order.
- **Error feedback:** server-side date/account/amount/balance/period/branch/rate/stock validation rejects invalid writes. The frontend displays a clear error notification; failed journal entries are not partially saved.
- **Accounting cycle retained:** dashboard/charts, business profile, chart of accounts, manual and CSV entry, General Journal, General Ledger, Trial Balance, Adjusted Trial Balance, ten adjustment types, Trading Account, Profit & Loss, Balance Sheet, closing, reopen-by-reversal, post-closing trial balance, print and PDF reports.

> **Source-data limit:** The supplied SQLite file has a blank business name and zero journal entries. The actual previous-practical 24 transactions and instructor adjustment figures were not supplied. They remain absent; do not use the isolated screenshot preview names/branch or invent academic transactions. Enter only source data you can verify.

## Local SQLite run

Requirements: Python 3.12+ recommended; Python 3.10+ may run the preserved local accounting app. Windows or macOS/Linux.

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
python init_db.py
python app.py
```

Open `http://127.0.0.1:5000`. Keep `DATABASE_URL` blank to use local `accounting.sqlite3`. Local compatibility mode retains the supplied single-book workflow. To test signup/login locally, set `APP_AUTH_REQUIRED=1` and `SECRET_KEY` in `.env`; local SQLite supports one initial owner workspace, while multi-business isolation requires Neon PostgreSQL.

## Neon multi-tenant mode

1. Create a Neon PostgreSQL database and use its pooled TLS connection string.
2. Set `DATABASE_URL`, `APP_AUTH_REQUIRED=1` and a long random `SECRET_KEY` in the runtime environment. Never commit `.env` or share secrets in chat.
3. The Vercel entrypoint initializes the public identity registry; each signup creates a generated `tenant_<hex>` schema with its own business profile, branches, accounts, entries, stock items/movements, reversal audit records, adjustments and reports. The schema value is generated server-side, checked against a strict format, and read from the signed session—not from a client-supplied tenant selector.
4. Open the site and create the owner's email/password and business profile. The first Head Office branch starts in the chosen business currency. Owners can add country branches in Business & Branches. Owners can add accountants/viewers under Settings & Import; local authenticated single-book mode also supports team accounts. Share temporary passwords securely yourself (email invitation/reset is not implemented yet).
5. Keep the SQLite source unchanged and back it up before migration. To migrate an old SQLite book into the owner's Neon workspace, use:

   ```bash
   python migrate_sqlite_to_postgres.py --sqlite accounting.sqlite3 --email owner@example.com
   ```

   The destination workspace must have no journal entries. Source SQLite is read-only; primary keys are preserved where safe; conflicting account identities or populated target journals stop migration. Reconcile record counts, business profile and statements before relying on the Neon copy.

## Currency and branches

- Each branch stores country, local currency and time zone. The company selects one reporting/base currency during onboarding.
- Transaction lines are input in the selected branch currency and validated as balanced before posting. The application stores original local debit/credit and a converted base debit/credit using the submitted rate. The consolidated ledger and statements calculate from base amounts; branch filter reports also show the base currency, enabling comparable branch reporting.
- If local currency equals base currency, rate is fixed to `1`. Otherwise the entry requires a positive rate meaning **base currency units per one local unit**. Foreign-currency line rounding must balance to the cent in both currencies or the entry is rejected.
- The rate suggestion is daily and may be unavailable for some currencies; it is never silently applied. Confirm the rate required by your policy and retain supporting records. Provider attribution is shown in the transaction UI.
- Local country/time-zone metadata is supported, but country-specific tax calculations, VAT/GST filings, localized statutory statements, intercompany eliminations, and branch-specific period closes are **not** part of this update.
- Changing reporting currency after the first posted entry is blocked. Choose the intended base currency during workspace setup.

## API and validation

See [`API.md`](API.md) for auth/CSRF rules, onboarding, team/branch endpoints, FX reference rates, payloads, report filters and error responses. Invalid or unbalanced transactions receive a 4xx JSON error; the UI displays it as a toast and does not save a partial journal. Viewer users cannot write. Closed periods cannot be edited until reopened with reversing entries; original closings are retained.

## GitHub/Vercel setup

Deployment uses `api/index.py` and `vercel.json`. Push the project root (where `app.py`, `requirements.txt`, `api/`, `templates/`, `static/` and `vercel.json` are directly present) to GitHub and import that repo in Vercel. Configure `DATABASE_URL`, `APP_AUTH_REQUIRED=1` and `SECRET_KEY` in Vercel's environment settings before deployment. Do not upload database files, `.env`, tokens or source transaction data to a public repository. A successful deployment and real Neon write/read test must be verified after credentials and project access are available; configuration files alone do not mean a live deployment exists.

## Tests

Run:

```bash
python -m unittest discover -s tests -v
node --check static/app.js
```

The automated suite exercises the existing accounting cycle, reports/PDFs, additive migrations, authentication/roles, branch currencies, FX conversion, branch-filtered reporting, weighted-average stock purchase/sale/COGS, oversell rejection, and audit-preserving transaction reversal in isolated temporary SQLite databases. It does **not** replace a live PostgreSQL schema-isolation/concurrency test or a Vercel deployment test; those require actual Neon/Vercel access. No live cloud test is claimed here.
