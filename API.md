# Accounting Book REST API

Local base URL: `http://127.0.0.1:5000`. Production uses the same Flask routes through `api/index.py`. JSON errors return `{"error":"..."}` and a non-2xx status. All state-changing requests require the session's `X-CSRF-Token`.

## Public identity and private workspaces

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/auth/status` | Session, role, CSRF token and whether workspace signup is available |
| POST | `/api/register` | Create a business workspace and first owner; requires email, password (12+ chars), `business_name`, optional `business_type`, `country`, `base_currency` (3-letter ISO code), `timezone`, `location` |
| POST | `/api/login` | Sign in by `email` and `password` |
| POST | `/api/logout` | End the current session |
| GET | `/api/health` | Liveness check |

On Neon, a workspace is provisioned in a separate validated PostgreSQL schema. The public identity registry stores the account's password hash, workspace schema and role. Requests use the schema stored in the signed session; clients cannot select another workspace schema. Business data is private by tenant. On local SQLite, signup is limited to the first user/book.

The owner can add workspace users from **Settings & Import**. Roles are `accountant` and `viewer` (read-only). The owner supplies a temporary password securely; the app does not send email invitations or provide password reset yet. A Neon login email is globally unique and can be a member of one workspace; local SQLite keeps team users within its one book.

## Workspace, business and branches

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/bootstrap` | Business profile, chart of accounts, branches and dashboard summaries in base currency |
| PUT | `/api/business` | Save company name, type, contact/location, country, base currency, timezone and accounting dates |
| GET | `/api/branches` | List active branches in the current workspace |
| POST | `/api/branches` | Add branch: `code`, `name`, `country`, `currency_code` (ISO), `timezone` |
| GET | `/api/team` | List workspace users (owner only on Neon) |
| POST | `/api/team` | Add a teammate: `email`, temporary `password` (12+ chars), `role` (`accountant` or `viewer`) |

Changing base currency is blocked once entries exist, to avoid silently changing historical values. Branch codes are unique within a workspace. Timezone/country values are descriptive; this release does not calculate country-specific tax or statutory filings.

## FX reference rate

`GET /api/fx/suggest?from=GBP&to=PKR` returns a daily indicative reference rate, update timestamp and attribution label. It uses the ExchangeRate-API open-access endpoint with a one-hour in-process cache. Displayed rates are **suggestions only**: confirm or override them with the rate approved for your accounting policy. If the service is unavailable or does not cover a currency, enter an approved rate manually. The app does not fetch or invent a rate for a posted transaction.

## Chart of Accounts

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/accounts` | List accounts |
| POST | `/api/accounts` | Create an account: `code`, `name`, `account_type`, `category`, `normal_balance`, optional `is_temporary` |
| DELETE | `/api/accounts/{id}` | Deactivate an account with no posted activity |

## Transaction entry and FX handling

`POST /api/entries` accepts `date`, `description`, optional `reference`, `entry_type` (`transaction` or `opening`), optional `branch_id` (defaults to head office), branch `currency_code`, `exchange_rate`, and either manual `lines` or an automatic `stock` object. Each manual line has `account_id`, `debit`, and `credit`. For backward compatibility the API still accepts an optional `memo`, but the standard entry form no longer exposes a memo/comment input. Amounts are entered in that branch's local currency. Debit and credit totals must match in local currency and, after cent rounding, in the reporting currency. The recorded line retains both local amounts and converted base amounts; the entry retains branch, currency and the applied rate. The rate means **base currency units for one local currency unit**.

For stock workflows, first create an item with `POST /api/stock/items`, then use `stock: {"type":"purchase"|"sale", "item_id": 1, "quantity": 2, "unit_price": 125.00, "counter_account_id": 9}`. A purchase automatically debits mapped inventory and credits cash/payables/equity; a sale debits cash/receivables, credits mapped sales, and posts COGS/inventory using the item's branch-level moving weighted-average cost. Available quantity, chronology, account mappings, and balancing are validated server-side. Items must be registered and mapped to an asset, revenue, and expense account. Stock is branch-local; reports consolidate the converted journal in base currency.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/entries?start=YYYY-MM-DD&end=YYYY-MM-DD&q=text` | List grouped journal entries, local amounts, branch metadata, and reversal status |
| POST | `/api/entries` | Post a balanced manual transaction/opening entry or automatic stock purchase/sale |
| PUT | `/api/entries/{id}` | Edit ordinary transaction/opening before a period close; stock and reversed entries cannot be edited |
| POST | `/api/entries/{id}/reverse` | Post a balanced reversal and retain the source; stock reversals must follow reverse chronological order |
| DELETE | `/api/entries/{id}` | Always rejected (405); posted entries are not permanently deleted |
| GET | `/api/report/journal` | General Journal in reporting/base currency |
| GET | `/api/report/ledger` | Ledger in reporting/base currency |

## Stock management

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/stock` | List stock items, branch-level on-hand quantity/value/weighted-average cost, and recent movements |
| POST | `/api/stock/items` | Create SKU, unit, and inventory/sales/COGS account mappings |
| POST | `/api/entries` | Use the `stock` payload above for an automatically balanced stock purchase or sale |

The weighted-average engine is perpetual, branch-scoped, and based on the local branch currency. Negative stock and backdated movements are rejected. Correct a stock entry by reversing later stock movements first; source and reversal journals remain in the register.

## CSV import

`POST /api/import` JSON body uses headers `date,description,account_code,debit,credit,reference`. One row per account line; shared reference/date/description group into one entry. Imported CSV defaults to the head-office branch currency. The endpoint validates account codes, dates, duplicates, non-negative values and debit-credit totals. Per-entry savepoints prevent partial imports. For a foreign-currency branch, use the Transaction Entry screen so branch and rate are explicit.

## Adjustments, closing and reports

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/adjustments` | List adjustment types and entries |
| POST | `/api/adjustments` | Post an instructor-approved balanced adjustment; legacy `notes` remain accepted by the API but are no longer a UI field |
| POST | `/api/close` | Post staged closing journals |
| POST | `/api/reset-closing` | Reopen through reversing journals; originals are retained |
| GET | `/api/report/{key}` | Fetch JSON report |
| GET | `/api/report/{key}/pdf` | Download PDF |

`key`: `journal`, `ledger`, `trial-balance`, `adjusted-trial-balance`, `trading`, `profit-loss`, `balance-sheet`, `closing`, `post-closing`. Add `?branch_id=ID` to filter a report to one branch; the amounts remain translated to the company's base currency. Without this filter, reports consolidate all branches. Closing-stage workflows operate on the workspace consolidated book.

When an entry is invalid (including an unbalanced entry or missing/invalid FX rate), the API rejects it and the browser shows an error notification; no partial journal is saved. Closed periods lock source modifications until they are reopened with reversals.
