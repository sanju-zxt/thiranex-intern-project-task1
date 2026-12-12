# Architecture

## Overview

Thiranex is a local sales analytics dashboard with a FastAPI backend and a static (build-free) browser frontend. Imported sales data is normalised into a canonical schema, stored in a local SQLite database, aggregated on the server, and rendered by the browser as KPI cards, charts, insights, and a transaction table.

## Request flow

1. The browser loads static files from `web/` (`index.html`, `css/styles.css`, `js/*.js`, `vendor/echarts.min.js`).
2. Frontend code calls the JSON API under `/api` (same origin by default).
3. FastAPI routers validate requests (`app/models.py`) and delegate to ingest/analytics modules.
4. `app/ingest.py` reads CSV/Excel/database sources, maps columns to the canonical schema, and writes rows into SQLite.
5. `app/analytics.py` reads filtered rows from SQLite, computes KPIs/aggregations/insights, and returns one dashboard payload.
6. The frontend renders the payload (charts via ECharts, table/insights/KPIs via DOM rendering).

## Module responsibilities

| Module | Responsibility |
|---|---|
| `app/config.py` | Frozen paths/constants (`DATA_DIR`, `DB_PATH`, canonical columns, limits, granularity values). |
| `app/db.py` | Frozen SQLite helpers: `init_db()`, `get_conn()`, `data_dir()`, `DB_PATH`, dataset table DDL/index creation. |
| `app/models.py` | Frozen Pydantic request/response models (API contract in code). |
| `app/ingest.py` | File/database import, column alias mapping, value coercion, row validation, dataset storage, metadata/filter/preview reads. |
| `app/analytics.py` | Filter parsing, SQL row selection, pandas aggregation, KPI deltas, trend/breakdowns/pareto/heatmap/insights/table payload, CSV export rows. |
| `app/routers/datasets.py` | Dataset endpoints: list/upload/import/demo/get/delete/preview/filters. |
| `app/routers/analytics.py` | `POST /api/datasets/{id}/query` endpoint. |
| `app/routers/export.py` | `GET /api/datasets/{id}/export` CSV download endpoint. |
| `app/main.py` | FastAPI app, CORS middleware, health endpoint, router mounting, static frontend mount. |
| `web/index.html` | Dashboard shell and required element IDs. |
| `web/css/styles.css` | Theme tokens, layout, component styling. |
| `web/js/api.js` | Fetch wrapper and API client (`TNX.api`). |
| `web/js/format.js` | Formatting helpers (`TNX.fmt`). |
| `web/js/state.js` | Central UI state/store (`TNX.state`). |
| `web/js/filters.js` | Filter UI wiring. |
| `web/js/charts.js` | KPI cards + ECharts rendering (`TNX.charts`). |
| `web/js/table.js` | Transaction table rendering (`TNX.table`). |
| `web/js/insights.js` | Insight rendering (`TNX.insights`). |
| `web/js/app.js` | App bootstrap and orchestration. |
| `scripts/generate_sample_data.py` | Deterministic demo dataset generator (CSV + XLSX). |
| `tests/` | Pytest suite (`conftest.py` sets isolated `TNX_DATA_DIR`). |

## Storage layout

- SQLite database: `data/sales.db` (or `$TNX_DATA_DIR/sales.db` when overridden).
- Metadata table: `datasets` (one row per imported dataset).
- Data tables: `ds_<id>` (one table per dataset, canonical columns only).
- Sample data: `data/sample/sales_2024_2025.csv` and `data/sample/sales_2024_2025.xlsx`.

The `datasets` table stores:

| Column | Purpose |
|---|---|
| `id` | 8-char dataset id |
| `name` | Display name |
| `table_name` | Physical SQLite table (`ds_<id>`) |
| `row_count` | Imported row count |
| `date_min` / `date_max` | Date bounds |
| `currency` | Currency code (default `INR`) |
| `source` | `csv`, `excel`, `sqlite`, `postgres`, `mysql`, or `demo` |
| `columns_json` | JSON list of canonical columns present |
| `created_at` | ISO 8601 UTC timestamp |

## Canonical schema

All imports are normalised to the canonical columns defined in `app/config.py`:

`order_date`, `order_id`, `customer_id`, `customer_name`, `product`, `category`, `region`, `channel`, `segment`, `quantity`, `unit_price`, `discount`, `revenue`, `cost`, `profit`.

Required inputs are `order_date`, `product`, and `revenue` (or `quantity` + `unit_price` so revenue can be derived). Missing optional values are defaulted/derived where safe (for example quantity defaults to 1, discount to 0, cost defaults to 60% of revenue when absent, profit derived from revenue-cost).

## Query contract and why one payload

The dashboard uses `POST /api/datasets/{id}/query` as the primary data endpoint. It returns the full UI payload for one filter state: `row_count`, `filters` echo, `kpis` (+ deltas), `trend`, `top_products`, `categories`, `regions`, `channels`, `segments`, `weekday`, `pareto`, `heatmap`, `insights`, and `table`.

Why a single payload:

- One request refreshes the whole dashboard consistently for the same filter state.
- The frontend does not need to coordinate multiple chart endpoints and reconcile partial failures.
- Server-side aggregation keeps metric definitions in one place.

## Caching and performance notes

- There is no Redis/external cache; responses are computed per request.
- SQLite is opened per request (`app/db.db.get_conn()`) with WAL mode and `synchronous=NORMAL`.
- Dataset tables get indexes on `order_date` and `product` (created by ingest/db helpers).
- Analytics reads filtered rows with parameterised SQL and aggregates in pandas.
- The query response includes a compact table block (first 200 rows, sorted by `order_date` desc). CSV export is a separate endpoint and is capped (export limit in analytics code).
- Trend granularity may be auto-adjusted for very large day/week ranges to keep point counts readable.

## Security notes

- Intended for local/single-user use. There is no authentication/authorisation layer.
- CORS is configured permissively (`*`) because the app is designed to run locally.
- Uploaded file size is capped by `MAX_UPLOAD_BYTES` (60 MB) in the upload route.
- CSV/Excel imports are parsed into data frames (not executed). Database import validates table identifiers and allows only read-only `SELECT`/`WITH` queries.
- SQL identifiers for dataset tables are validated before use (`ds_<id>` pattern); query values are parameterised.
- Database connection errors are sanitised to avoid leaking credentials.
- No secrets are stored in the repo; runtime data is local (`data/` is runtime state, sample files are generated).