# Original project vs Accounting Book update

This update modifies the uploaded Flask accounting project in place and preserves its existing accounting cycle/frontend structure.

| Area | Supplied source | Accounting Book update |
|---|---|---|
| Brand | Ledgerly/Computerized Accounting branding | Accounting Book name and selected logo integrated in auth and app shell |
| User/business setup | Single local book; no business self-onboarding | Email/password onboarding creates a private business workspace; name/country/base currency/time zone fields |
| Multi-business data | SQLite book | Neon/PostgreSQL design uses validated schema-per-tenant storage and shared identity registry; live PostgreSQL isolation not yet tested |
| Team users | Single-user workflow | Owner can add accountant or viewer roles on Neon; viewer writes are blocked. Manual password sharing; no email invitation/reset yet |
| Branches | Not supported | Branch code, country, local currency and time zone; transaction entry selects branch |
| Currency handling | One implicit local currency | Retains local amounts/rate and converted base amounts; consolidated financial reports use base currency; optional branch report filter |
| Exchange rate | No FX | Daily indicative suggestion with provider attribution; manual override; invalid/missing rates reject the entry |
| Validation UX | Backend validation existed | Branch/currency/rate and conversion-balancing validation with visible frontend error toast |
| Accounting modules | Dashboard, accounts, transactions, reports, CSV/PDF, adjustments and closing | Preserved; dashboard adds requested shortcuts. Entries update reports automatically; stock purchases/sales use branch-level weighted-average costing |
| Transaction correction | Deletion/edit workflow | Delete Transactions posts a balanced reversal and retains the original; permanent deletion is disabled |
| Tests | Earlier six-test suite | Ten current tests passed; browser preview exercised quick links, stock purchase/sale, weighted-average summary and reversal; no live Neon/Vercel tests |

## Screenshots

The separate `Accounting_Book_Screenshots.zip` contains individual screenshots for signup/login, dashboard quick links, accounting modules, branches/FX, weighted-average stock management, stock purchase/sale entry, reversal/audit, and validation. These are from disposable local preview data, not a published Vercel website.

## Data and cloud status

The source DB has a blank business name and no journal entries. The previous practical's 24 transactions and instructor figures remain unavailable; none were invented. Neon tenant-schema/persistence/migration and hosted Vercel deployment remain unverified without database credentials and authorized Vercel project access. See `COMPLETION_REPORT.md`.
