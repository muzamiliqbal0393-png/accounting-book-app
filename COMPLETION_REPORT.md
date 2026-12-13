# Accounting Book update — implementation and verification status

## Existing project preserved

The provided Computerized Accounting System was updated in place; it was not replaced with a new framework or a redesigned frontend. The supplied project brand has been changed to **Accounting Book** and uses the logo selected for this update. Existing Flask/Python accounting routes, original UI sections, accounting calculations, reports, CSV import, PDF printing and close/reopen journals remain in the project.

## Implemented changes

- Workspace onboarding accepts email/password, business name/type, country, reporting currency and time zone. Passwords use Werkzeug salted hashes, sessions are HttpOnly/SameSite, write APIs require CSRF, sign-out is available, and viewer role writes are blocked.
- On Neon/PostgreSQL, each registered business is created in an isolated `tenant_<random hex>` schema. Public identity registry stores email, password hash, schema mapping and owner/accountant/viewer role. Tenant schema identifiers are server-generated and format-validated; clients do not choose a schema.
- Business profile supports country/base currency/time zone. Branches have unique code, name, country, local currency and time zone.
- Journal lines retain original local amounts and converted base amounts; entries retain branch, currency and rate. Both local-currency and converted rounded totals are validated as balanced. Base currency changes are blocked after postings.
- Reports can be filtered by branch and remain denominated in the company's base currency; unfiltered statements consolidate all branches in base currency.
- Daily indicative exchange rate suggestions use the open ExchangeRate-API endpoint with an attribution link and one-hour process cache. The rate is only suggested; the user confirms/overrides it. API failure/unsupported pairs return an error and never auto-post. Manual rates remain available.
- The dashboard now exposes the requested quick-access modules: Dashboard, New Transaction, Delete Transactions, Accounts, General Journal, General Ledger, Trial Balance, Stock Management, Trading Account, Profit & Loss Account, and Balance Sheet. Financial summaries and reports are recalculated from posted journal entries.
- Stock items support branch-local perpetual inventory using moving weighted-average cost. Purchases auto-post inventory against cash/payable/equity; sales auto-post cash/receivable, sales revenue, COGS, and inventory reduction. Negative stock and backdated movements are rejected. Stock summary shows on-hand quantity, average cost, and stock value.
- “Delete Transactions” is implemented as a balanced reversal, not physical deletion: original source and reversal journals remain auditable. Stock reversals must be performed in reverse movement order; the API DELETE route fails closed with 405.
- Optional transaction-line memo/comment and adjustment-notes inputs were removed from the user interface. Required transaction description remains; previously stored memo/notes data and API compatibility are retained.
- Invalid business dates, accounts, branch/currency/rate, stock availability/chronology and balance errors are rejected with JSON errors; UI catches them and displays toast notifications. Tests verified blocked unbalanced entries and blocked overselling.
- Migration CLI selects the destination tenant by owner email (or a strictly formatted internal schema option), opens SQLite read-only, checks target emptiness/conflicts, preserves IDs where safe, and verifies row counts.

## Test results actually run

- `python -m py_compile app.py init_db.py migrate_sqlite_to_postgres.py api/index.py tests/test_accounting.py` — passed.
- `python -m unittest discover -s tests -v` — **10 passed** after the dashboard, stock, reversal, and role/auth changes. Coverage includes accounting-cycle calculations, adjustment types, journal/ledger/trial balances, close/reversal, CSV/date validation, PDF reports, auth setup/login/CSRF/password hashing, owner-created local team users, viewer read-only enforcement, branch creation, local-to-base conversion, branch-filtered trial balance, weighted-average purchases/sales/COGS, oversell rejection, safe transaction reversal, SQL adapter contract and additive migration.
- `node --check static/app.js` — passed.
- Browser preview on a disposable SQLite DB — dashboard quick links, stock-item registration, automated weighted-average purchase and sale entry, stock-on-hand update, and the audit-preserving reversal page were exercised with no browser page errors. Earlier preview also exercised auth, UK/GBP branch and FX suggestion, blocked unbalanced posting, branch report selection and local team account. Preview/test users and records were confined to disposable DBs and removed after capture; no real books were changed.
- `.env.example` contains no credentials. Refreshed app and screenshot ZIPs were built and their contents/integrity checked.

## Not yet verified / limitations

- No live Neon credentials were provided. The tenant-schema provisioning, workspace isolation, PostgreSQL DDL, concurrent signup, FX-persistence and PostgreSQL migration have not been run against an actual PostgreSQL server. A test of the qmark adapter/schema contract is not a live persistence test.
- No Vercel deployment is confirmed. Earlier connector project access was denied; a live URL must not be claimed.
- Country/tax localization is basic metadata only. Tax/VAT/GST filings, localized statutory statements, intercompany eliminations and branch-specific period closes are not implemented. Branch-filtered statements remain in base currency.
- The in-memory FX rate cache resets on serverless cold starts; the public provider is daily, indicative, requires attribution, and might not support every pair. Manual approved rates are the fallback.
- Team users are created with temporary passwords and the owner must share those securely. Email invitations, password reset and email verification are not implemented.
- Supplied SQLite file has blank business name and zero entries. The original business name, 24 practical transactions and instructor adjustments remain missing and are not fabricated.

## Security and data notes

The original SQLite file and `accounting_original.sqlite3` backup remain preserved. Screenshot preview DBs, sample stock items, and preview transactions/users are temporary and isolated; no real transaction data or secrets are included. Stock posting uses weighted average and a branch-local ledger; configure and validate actual inventory-account mappings and opening stock before production. Keep `.env`, Neon credentials, database backups and real books out of GitHub. Owner registration is open in Neon mode; consider adding email verification/rate limiting before public launch.
