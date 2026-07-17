# Read My Data

A local-first analytics workspace for travel operations, CRM pipelines, marketing performance, customer service, supplier/procurement performance, workforce performance, inventory/capacity performance, pricing/yield performance, payments/collections, bank cash flow, budget-versus-actual performance, customer reviews/reputation, customer loyalty/retention, and financial-statement diagnostics. Upload bookings, leads/opportunities, campaign exports, service tickets, supplier transactions, anonymous workforce records, capacity allotments, pricing records, invoice and receivable records, bank transactions, budget records, structured reviews or survey responses, anonymized customer summaries, or three-statement XLSX and text-based PDF statements and ask verified questions about operations, conversion, marketing efficiency, service quality, procurement exposure, people performance, capacity risk, pricing discipline, collections, bank balances and cash movement, budget control, reputation, repeat behavior, retention risk, profitability, liquidity, leverage, and business constraints.

The application deliberately does **not** execute model-generated SQL or Python. It maps spreadsheet columns to small travel, CRM, marketing, customer-service, supplier, workforce, inventory, pricing, payments, banking, budget, reputation, loyalty, and finance semantic models and constructs allowlisted calculations on the server. If it cannot interpret a question, it asks for clarification instead of substituting an unrelated calculation.

## Run locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.server:app --reload --port 8000
```

Open <http://localhost:8000>.

### Optional password protection

Set a password and stable signing secret before starting the server:

```bash
READMYDATA_PASSWORD='choose-a-strong-password' \
READMYDATA_SECRET='a-long-random-signing-secret' \
READMYDATA_ENCRYPTION_KEY='a-separate-long-encryption-passphrase' \
READMYDATA_RETENTION_DAYS='90' \
.venv/bin/uvicorn app.server:app --port 8000
```

Without `READMYDATA_PASSWORD`, the local application remains open as before. This is a single-workspace password gate, not multi-user identity management.

### Optional multi-user accounts

For private per-user workspaces, provide a JSON username/password map instead of the shared password:

```bash
READMYDATA_USERS='{"alice":"use-a-strong-password","bob":"use-another-strong-password"}' \
READMYDATA_SECRET='use-a-long-random-signing-secret' \
.venv/bin/uvicorn app.server:app --host 127.0.0.1 --port 8000
```

Workspace lists, stored files, audit activity, feedback, exports, and in-memory sessions are isolated by authenticated user. A user can create a team and share selected source workspaces with configured accounts: viewers can analyze and export, editors can also correct mappings and business definitions, and admins can manage members, sharing, and deletion. Saved reports and management dashboards remain personal to the user who creates them. Environment passwords are suitable for controlled pilots; production deployments should connect an external identity provider and store password hashes rather than plaintext configuration.

### Hashed production credentials

Generate a PBKDF2 credential without placing the plaintext password in configuration:

```bash
.venv/bin/python scripts/hash_password.py
```

Then configure the printed value, a stable signing secret, encrypted storage, secure cookies behind HTTPS, and retention:

```bash
READMYDATA_USER_HASHES='{"analyst":"pbkdf2_sha256$600000$...$..."}' \
READMYDATA_SECRET='a-long-random-signing-secret' \
READMYDATA_ENCRYPTION_KEY='a-separate-long-encryption-passphrase' \
READMYDATA_COOKIE_SECURE='true' \
READMYDATA_SESSION_SECONDS='43200' \
READMYDATA_RETENTION_DAYS='90' \
.venv/bin/uvicorn app.server:app --host 127.0.0.1 --port 8000
```

Authenticated sessions are signed and expire server-side. Browser mutation requests with a foreign `Origin` are rejected. `/api/security/status` reports remaining production-baseline gaps.

`READMYDATA_ENCRYPTION_KEY` is optional. When set, persisted uploads are encrypted at rest and only materialized temporarily while a restored workspace is open. Keep this value stable and backed up: encrypted workspaces cannot be recovered if the key is lost or changed.

`READMYDATA_RETENTION_DAYS` is optional and disabled by default. Set it to a positive whole number to delete inactive workspaces older than that many days. Retention deletions are recorded in the metadata-only audit trail.

### Optional email delivery

Email delivery sends the same expiring, download-limited Excel snapshot used by secure links. Configure SMTP and the public HTTPS origin recipients can reach:

```bash
READMYDATA_PUBLIC_BASE_URL='https://reports.example.com' \
READMYDATA_SMTP_HOST='smtp.example.com' \
READMYDATA_SMTP_PORT='587' \
READMYDATA_SMTP_USERNAME='smtp-user' \
READMYDATA_SMTP_PASSWORD='smtp-password' \
READMYDATA_EMAIL_FROM='reports@example.com' \
READMYDATA_SMTP_STARTTLS='true' \
.venv/bin/uvicorn app.server:app --host 127.0.0.1 --port 8000
```

Use `READMYDATA_SMTP_SSL=true` with the provider's implicit-TLS port instead of STARTTLS when required. SMTP credentials are never returned to the browser or written to audit events. Outside localhost, `READMYDATA_PUBLIC_BASE_URL` must use HTTPS.

### Optional QuickBooks Online connection

Create an Intuit Developer app with the QuickBooks Online Accounting scope and register the exact callback URL. Tokens are owner-scoped and encrypted in SQLite, so `READMYDATA_ENCRYPTION_KEY` is mandatory:

```bash
READMYDATA_ENCRYPTION_KEY='a-stable-separate-encryption-passphrase' \
READMYDATA_QUICKBOOKS_CLIENT_ID='your-intuit-client-id' \
READMYDATA_QUICKBOOKS_CLIENT_SECRET='your-intuit-client-secret' \
READMYDATA_QUICKBOOKS_REDIRECT_URI='https://reports.example.com/api/connectors/quickbooks/callback' \
READMYDATA_QUICKBOOKS_ENVIRONMENT='production' \
.venv/bin/uvicorn app.server:app --host 127.0.0.1 --port 8000
```

Use `sandbox` for an Intuit sandbox company and `production` for a live company. In Financials mode, connect the company, choose two to five calendar years, and import. The connector requests read-only accounting access, retrieves Profit and Loss, Balance Sheet, and Cash Flow reports one year at a time, and converts them into a normal verified financial workspace. Disconnecting revokes the refresh token but preserves workspaces already imported.

### Optional Xero connection

Create a Xero OAuth 2.0 web app and register the exact callback URL. The connector uses current granular read scopes for Profit & Loss, Balance Sheet, Bank Summary, and organisation metadata. Tokens remain owner-scoped and encrypted, so the same stable `READMYDATA_ENCRYPTION_KEY` requirement applies:

```bash
READMYDATA_ENCRYPTION_KEY='a-stable-separate-encryption-passphrase' \
READMYDATA_XERO_CLIENT_ID='your-xero-client-id' \
READMYDATA_XERO_CLIENT_SECRET='your-xero-client-secret' \
READMYDATA_XERO_REDIRECT_URI='https://reports.example.com/api/connectors/xero/callback' \
.venv/bin/uvicorn app.server:app --host 127.0.0.1 --port 8000
```

In Financials mode, connect Xero, explicitly select the organisation when the consent covers more than one tenant, choose two to five calendar years, and import. Xero's Accounting Reports API does not expose a verified Statement of Cash Flows endpoint. The connector therefore imports Bank Summary as a cash-movement sheet and never represents it as operating cash flow. Disconnect removes the selected tenant connection from Xero while preserving already imported workspaces.

## Test

```bash
.venv/bin/pytest -q
```

## Deploy and operate

The container runs as an unprivileged user, persists application state in `/data`, applies SQLite migrations on startup, and exposes separate liveness and readiness checks. Create production configuration before starting it:

```bash
cp .env.production.example .env.production
.venv/bin/python scripts/hash_password.py
# Put the generated credential and new independent secrets in .env.production.
docker compose up -d --build
docker compose ps
```

Put an HTTPS reverse proxy or private application gateway in front of the bound `127.0.0.1:8000` port. Keep `READMYDATA_COOKIE_SECURE=true` in production. This release must run with one application worker because active analytical datasets are process-local and SQLite is the persistence layer; scale vertically or deploy one isolated instance per pilot group.

Operational endpoints:

- `GET /api/health` is a process liveness check.
- `GET /api/ready` verifies SQLite integrity, write access, migration level, and bundled templates; it returns HTTP 503 if the app should not receive traffic.
- `GET /api/metrics` provides Prometheus-format request, error, duration, session, workspace, schema, and uptime metrics.
- Every response has an `X-Request-ID`. Request logs are single-line JSON and intentionally exclude query strings, form bodies, credentials, and uploaded data.

### Migrations

Migrations are versioned in the `schema_migrations` table and run transactionally whenever `WorkspaceStore` starts. They can also be applied explicitly before a release:

```bash
READMYDATA_DATA_DIR=/path/to/data .venv/bin/python scripts/migrate.py
```

### Backup and restore

Create a consistent SQLite and upload archive while the service is running:

```bash
READMYDATA_DATA_DIR=/path/to/data \
  READMYDATA_ENCRYPTION_KEY='the-current-key' \
  .venv/bin/python scripts/backup.py --output-dir /secure/backup/location
```

The permission-restricted archive contains `workspaces.sqlite3`, `uploads/`, generated secure-link snapshots in `report_deliveries/`, and a manifest with the schema version and item count. Back up the encryption key separately in an approved secret manager—encrypted uploads cannot be restored without it.

To restore, stop the service, extract the database and `uploads/` directory into an empty data directory, configure the original encryption key, run `scripts/migrate.py`, then start the service and confirm `/api/ready`. Test the restore procedure periodically; an untested backup is not a recovery plan.

## Current scope

- Streamed uploads with a 25 MB limit
- CSV, TSV, and first-sheet XLSX ingestion
- Automatic mapping to standard travel fields
- Automatic CRM lead/opportunity mapping with pipeline-stage detection
- CRM pipeline report covering conversion, open pipeline value, won value, channel and salesperson performance, lost reasons, and sales-cycle duration
- Verified CRM question families with visible calculations, charts, coverage checks, saved workspaces, and formatted Excel export
- Automatic campaign-performance mapping for campaign, date, channel, platform, market, destination, spend, funnel, revenue, and customer fields
- Marketing performance reports covering ROAS, cost per lead, cost per booking, lead-to-booking conversion, click-through rate, channel efficiency, and attributed revenue
- Verified marketing question families with date/channel filters, analysis coverage, saved workspaces, pilot measurement, and formatted Excel export
- Automatic customer-service mapping for tickets, dates, statuses, issues, channels, priorities, agents, destinations, service times, satisfaction, refunds, compensation, and repeat contacts
- Customer-service reports covering ticket volume, open backlog, resolution rate and speed, first response, CSAT, refund exposure, compensation cost, and reopened-ticket rate
- Verified service question families with date/status filters, issue and agent comparisons, analysis coverage, saved workspaces, pilot measurement, and Excel export
- Automatic supplier-transaction mapping for suppliers, categories, destinations, payments, spend, units, delivery reliability, failures, quality, and supported revenue
- Supplier performance reports covering spend concentration, outstanding payments, on-time delivery, service-failure rate, quality, unit cost, and margin contribution
- Verified supplier question families with date/payment filters, analysis coverage, saved workspaces, pilot measurement, formatted Excel export, and a directly uploadable template
- Automatic anonymous workforce mapping for employee IDs, status, department, role, location, manager, employment type, dates, cost, capacity, attendance, development, and performance fields
- Workforce performance reports covering active headcount, turnover and retention, salary cost, FTE, absence, overtime, performance, engagement, training, productivity, and tenure
- Verified workforce question families with hire-date/status filters, aggregate comparisons, privacy-header checks, saved workspaces, pilot measurement, Excel export, and a directly uploadable template
- Automatic inventory and allotment mapping for products, suppliers, destinations, capacity, bookings, availability, releases, expiry, pricing, revenue, commitments, and release deadlines
- Inventory and capacity reports covering utilization, unsold units, expired-capacity rate, overbooking, seven-day release exposure, supplier commitments, pricing, revenue, and contribution
- Verified inventory question families with snapshot-date/status filters, product and supplier comparisons, saved workspaces, pilot measurement, Excel export, and a directly uploadable template
- Automatic pricing-record mapping for products, markets, channels, customer segments, status, list/quoted/selling prices, units, capacity, revenue, costs, competitors, and lead time
- Pricing and yield reports covering weighted realization, leakage, discount rate, average selling price, margin, capacity yield, competitive position, cancellations, and booking lead time
- Verified pricing question families with date/status filters, product and channel comparisons, saved workspaces, pilot measurement, Excel export, and a directly uploadable template
- Automatic invoice and receivable mapping for accounts, bookings, due and payment dates, statuses, channels, salespeople, payment methods, invoiced and collected value, deposits, refunds, and collection days
- Payments and collections reports covering outstanding and overdue balances, collection rate and speed, deposit shortfalls, refund exposure, payment-method mix, and monthly cash collection
- Verified payments question families with invoice-date/status filters, account and channel comparisons, saved workspaces, pilot measurement, Excel export, and a directly uploadable template
- Automatic bank-statement mapping for transaction IDs, dates, accounts, banks, descriptions, counterparties, categories, transaction types, references, currencies, signed amounts or debit/credit pairs, and running balances
- Bank cash-flow reports covering inflows, outflows, net movement, latest and minimum balances, overdraft days, monthly trends, unusually large outflows, and category, counterparty, description, and account comparisons
- Verified banking question families with date/type filters, explicit mixed-currency limitations, saved workspaces, pilot measurement, Excel export, and a directly uploadable bank-statement template
- Automatic budget-record mapping for reporting periods, line items, account types, departments, cost centers, projects, owners, markets, destinations, actuals, budgets, forecasts, commitments, and prior-year amounts
- Budget-versus-actual reports covering signed and adverse variance, utilization, forecast gaps, commitment exposure, budget pressure, prior-year growth, accountability rankings, and monthly trends
- Verified budget question families with period/account-type filters, revenue-shortfall and cost-overspend semantics, saved workspaces, pilot measurement, Excel export, and a directly uploadable template
- Automatic structured review and survey mapping for sources, segments, markets, destinations, packages, salespeople, topics, response status, sentiment labels, ratings, NPS, response time, recovery, refunds, and repeat-customer flags
- Customer reputation reports covering average rating, Net Promoter Score, positive and negative review rates, response speed, recovery resolution, review-linked refunds, loyalty, recurring themes, and monthly trends
- Verified reputation question families with review-date/response-status filters, package and source comparisons, saved workspaces, pilot measurement, Excel export, and a directly uploadable privacy-safe template
- Automatic anonymized customer-summary mapping for customer IDs, booking dates, status, segment, market, tier, acquisition source, destination, account ownership, booking behavior, value, passengers, points, and recency
- Customer loyalty and retention-signal reports covering repeat and active rates, recency risk, customer value, cancellation behavior, point redemption, segment performance, acquisition cohorts, and transparent data limitations
- Verified loyalty question families with first-booking/status filters, segment and tier comparisons, saved workspaces, pilot measurement, Excel export, and a directly uploadable privacy-safe template
- Verified count, sum, average, ranking, and cancellation-rate calculations
- Direct natural-language conclusions, visible SQL, tables, and bar charts
- Controlled open-ended analysis planning that turns a management objective into ranked, preflighted, allowlisted question steps; unavailable steps are blocked by the current mapping and executable steps still use the verified semantic engines
- Secure Google Sheets link import for link-accessible spreadsheets, with strict docs.google.com parsing, restricted HTTPS redirects, bounded XLSX downloads, no Google-password handling, and reuse of the standard mapping, privacy, workspace, report, planner, and export pipeline
- Persistent saved report views with owner-scoped names, operational filters, source-workspace linkage, one-click reruns, rename/delete controls, run counts, last-run timestamps, duplicate-name protection, and automatic cleanup when a workspace is deleted
- Timezone-aware daily, weekly, and monthly refresh schedules for saved reports, with restart-safe persistence, automatic background execution, run-now/pause/resume/edit/remove controls, and visible next-run, success, and failure status
- Secure Excel snapshot delivery links with hashed bearer tokens, 1–30 day expiry, bounded download counts, link rotation and revocation, anonymous recipient downloads, private no-store responses, audit events, artifact cleanup, and backup coverage
- Optional SMTP delivery of secure snapshot links with validated single-recipient addresses, STARTTLS or implicit TLS, configurable public HTTPS origins, failure cleanup, privacy-minimized audit events, and visible configuration status
- Persistent owner-scoped management dashboards that combine saved reports across workspaces, retain compact KPI snapshots and refresh status, refresh all views together, update automatically when a saved report reruns, and clean up references when reports or workspaces are deleted
- White-label client portals with configurable brands, colors, logos, support contacts, private/public policies, approval-gated dashboard and management-pack publications, custom-domain routing, automatic draft fallback when published resources disappear, and source-data minimization
- Expiring, revocable, view-limited private portal links whose bearer tokens are hashed and shown once; public portals and private links use no-store responses, strict content security, and audit events
- Origin-controlled embedded analytics with explicit HTTPS allowlists, browser-enforced `frame-ancestors` policies, public embed code, one-time private embed URLs, and direct rejection of requests from disallowed origins
- Agency-supplied travel benchmark profiles with traceable source labels and live favorable/unfavorable comparisons for margin, cancellation, conversion, profit per passenger, and customer concentration
- Specialist package and market enrichment records with regions, seasonality, risk levels, operational notes, source URLs, and exact-match coverage against the active travel file
- Dated, source-linked competitor price and availability observations with live USD price-gap comparison against mapped package revenue per passenger
- Additional verified Excel templates for tour-operator bookings, hotel capacity, DMC supplier control, and corporate-travel CRM
- Named-account team workspaces with explicit viewer, editor, and admin roles; selective source-workspace sharing; revocation-aware access; private personal reports and dashboards; member and sharing controls; and auditable team changes
- Session locking, one-hour expiry, and temporary-file cleanup
- Safe DOM rendering of uploaded and generated content
- Three-statement financial diagnostics, reconciliation, and data-quality scoring
- Text-based financial PDF extraction for clearly titled income statement, balance sheet, and cash-flow pages, with a 100-page safety bound, signature validation, saved-workspace restore, explicit rejection of scanned/image-only documents, and reuse of the verified financial mapping and calculation engine
- QuickBooks Online OAuth connection with one-time state validation, owner-scoped encrypted token storage, automatic access-token refresh, sandbox/production separation, revocation-aware disconnect, and two-to-five-year Profit and Loss, Balance Sheet, and Cash Flow imports into the verified financial engine
- Xero OAuth connection with current granular read scopes, one-time state validation, explicit multi-tenant selection, encrypted owner-scoped rotating tokens, automatic refresh, tenant-specific disconnect, two-to-five-year Profit & Loss and Balance Sheet imports, and honestly scoped Bank Summary cash movement
- Durable local workspaces with saved field mappings
- Filter-aware agency health reports and formatted Excel exports
- A 59-question paraphrase evaluation set covering supported and deliberately unsupported requests
- Transaction-level customer concentration and recurring-versus-one-time revenue analysis when those fields are supplied
- Explainable one-off booking detection with a workspace-specific materiality threshold
- Explainable month-over-month movement alerts with a workspace-specific change threshold
- Monthly, quarterly, or annual performance trends with configurable fiscal-year start months
- Narrative note-sheet screening for one-offs, impairments, restructuring, reclassifications, policy changes, and related-party disclosures
- Optional user-supplied peer benchmark sheets with favorable/unfavorable ratio comparisons and source labels
- Benchmark metadata validation for period alignment, industry context, and source references
- Per-metric benchmark methodology showing formulas, units, favorable direction, company/peer periods, and comparability warnings
- Excel export hardening against formula injection and illegal spreadsheet control characters
- XLSX archive validation for malformed files, unsafe paths, entry-count abuse, and decompression expansion
- Browser security headers covering framing, MIME sniffing, referrers, device permissions, and content sources
- Optional password gate with signed HTTP-only sessions, logout, and login-attempt throttling
- Optional named user accounts with owner-scoped workspaces, activity, storage usage, and pilot feedback
- Optional encrypted-at-rest workspace uploads with permission-restricted temporary materialization and crash cleanup
- Metadata-only audit trail for uploads, opens, deletes, mapping changes, definitions, exports, and authentication events
- Optional inactivity-based workspace retention with storage usage and policy visibility
- Workspace-specific management scope, profit definition, confirmed/cancelled statuses, and row-based or unique-lead conversion semantics
- Opt-in per-answer pilot feedback with notes, interpretation metadata, audit events, and formula-safe regression CSV export
- Pilot-readiness summary showing rated answers, correctness rate, review backlog, mode breakdown, and most-reviewed metrics
- Automatic question-coverage measurement showing unsupported rate, recurring missing question families, exact repeated requests, mode breakdown, and a safe CSV export
- Structured terminology-confusion reviews that identify and rank misunderstood terms overall and by analysis mode
- Pilot-only release scorecard with versioned thresholds, mode-level blockers, insufficient-sample handling, and CSV export
- Pilot evidence qualification that separates real anonymized agency workbooks from synthetic and demo runs; only qualified evidence affects release gates
- Header-only pilot privacy intake check that flags likely direct identifiers and prevents risky workbooks from qualifying as real evidence
- Deduplicated regression-case JSON export generated only from answers explicitly marked correct
- Per-workbook analysis coverage checklist showing which diagnostics are ready, partial, optional, or blocked by missing fields
- Guided upload onboarding with directly uploadable travel, CRM pipeline, marketing performance, customer-service, supplier-performance, workforce-performance, inventory-capacity, pricing-yield, payments-collections, bank-statement, budget-versus-actual, customer-reputation, customer-loyalty, and three-statement financial Excel templates
- Structured anonymized pilot runs with consent confirmation, mode-specific question checklists, task-level ratings, progress gates, and run-linked feedback exports
- Durable upload-to-first-answer and pilot-start-to-first-answer timing, including unsuccessful-run denominators and mode-level medians
- Mapping reliability measurement covering automatic completeness, manual correction rates, failed validation attempts, and recurring missing or corrected fields
- Structured answer-review categories with interpretation-error rates, mode breakdowns, recurring failure categories, notes, and export support
- PBKDF2-hashed credentials, server-enforced session expiry, secure-cookie configuration, cross-origin mutation protection, failed-login auditing, and security-readiness checks
- Versioned SQLite migrations with safe upgrades from legacy workspace schemas
- Consistent database-and-upload backup archives with restore metadata and restricted permissions
- Container and Compose deployment packaging with a non-root runtime and persistent data volume
- Structured request logs, correlation IDs, Prometheus metrics, and distinct liveness/readiness endpoints

## Deliberate next steps

1. Run anonymized pilot sessions with real agency and finance users; convert “Needs review” feedback into regression cases.
2. Validate reporting scope, profit, status, deposit, and conversion definitions against each pilot participant's source system.
3. Replace environment-configured accounts with an external identity provider and centralized secrets before multi-tenant production use.
4. Connect `/api/metrics` and `/api/ready` to the chosen monitoring platform and define alert thresholds, ownership, and escalation procedures.
