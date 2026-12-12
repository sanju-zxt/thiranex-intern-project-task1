# Thiranex Sales & Revenue Analysis Dashboard

Local, build-free sales analytics dashboard: import CSV/Excel/SQLite/Postgres/MySQL data, filter it, and read revenue KPIs, trends, product performance, and rule-based insights in one browser view.

## What it does

- Import sales data from CSV/Excel upload, SQLite/Postgres/MySQL import, or the bundled demo dataset.
- Show KPI cards with period-over-period deltas (revenue, orders, units, AOV, profit, margin).
- Render 8 interactive charts (trend, category mix, top products, region, channel, weekday, Pareto concentration, category x period heatmap).
- Filter by date range, preset windows, granularity, product/customer search, region, category, channel, and segment.
- Generate rule-based insights from the filtered data (no LLM).
- Show a sortable, paginated transaction table for the filtered rows.
- Export the filtered rows as a CSV download (UTF-8 BOM).
- Switch between dark and light themes; the UI is static HTML/CSS/JS (no build step).

## Quick start

### Windows (PowerShell)

```powershell
cd C:\Users\Sanju\Projects\thiranex-intern-project
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\generate_sample_data.py
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000`.

One-command alternative (creates `.venv`, installs deps, generates demo data if missing, starts the server):

```powershell
.\run.ps1
```

### macOS / Linux (bash)

```bash
cd /path/to/thiranex-intern-project
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python scripts/generate_sample_data.py
uvicorn app.main:app --reload
```

Or:

```bash
chmod +x run.sh
./run.sh
```

## Screenshots

| View | Preview |
|---|---|
| Dashboard (dark) | ![Dashboard dark theme showing KPI cards, charts, insights, and the transaction table](docs/screenshots/dashboard-dark.png) |
| Dashboard (light) | ![Dashboard light theme showing the same analytics view in the light palette](docs/screenshots/dashboard-light.png) |
| Upload | ![Upload modal for importing a CSV or Excel dataset](docs/screenshots/upload.png) |
| Filters | ![Filter rail with date range, granularity, search, and dimension filters](docs/screenshots/filters.png) |

Screenshots are captured by the project screenshot task and stored under `docs/screenshots/`.

## Features

| Area | What it includes |
|---|---|
| Data import | CSV/Excel upload (`.csv`, `.xlsx`, `.xls`), database import (`sqlite`, `postgres`, `mysql`), bundled demo dataset loader. |
| KPI cards | Revenue, orders, units, AOV, profit, margin, customers, discount rate; deltas vs the previous equal-length window. |
| Charts | Revenue/profit trend, category mix, top products, region performance, channel split, weekday pattern, Pareto concentration, category x period heatmap (ECharts). |
| Filters | Date from/to, presets (7D/30D/90D/1Y/All), granularity (day/week/month/quarter/year), product/customer search, region/category/channel/segment multi-select, reset. |
| Insights | 4-6 deterministic insights computed from filtered data (momentum, top product, concentration, discount leakage, regional spread, weekday pattern). |
| Table | Filtered transaction rows (sorted by `order_date` desc, first 200 rows returned by the query API), with table search and pagination controls in the UI. |
| Export | Filtered CSV download via `GET /api/datasets/{id}/export` with the same filter query params. |
| Theme | Dark/light toggle (`data-theme` on `<html>`), persisted in browser local storage. |

## Import your own data

Accepted file types: `.csv`, `.xlsx`, `.xls` (max 60 MB).

The importer normalises column names case/space/underscore-insensitively and accepts common aliases (for example: `Order Date`/`date`, `Sales`/`Amount`/`Total`/`Revenue`, `Qty`/`Units`/`Quantity`). Unknown columns are ignored and reported by the ingest layer.

Minimum required columns:

- `order_date` (or an accepted date alias)
- `product` (or an accepted product/item alias)
- `revenue` (or an accepted sales/amount alias) **or** enough data to derive it (`quantity` + `unit_price`, with optional `discount`)

Common optional columns: `order_id`, `customer_id`, `customer_name`, `category`, `region`, `channel`, `segment`, `quantity`, `unit_price`, `discount`, `cost`, `profit`.

Demo data files live under `data/sample/` after generation:

```powershell
.\.venv\Scripts\python.exe scripts\generate_sample_data.py
```

This creates `data/sample/sales_2024_2025.csv` and `data/sample/sales_2024_2025.xlsx` (24 months of deterministic sample sales data).

## How the numbers are calculated

- **Revenue**: sum of `revenue` over the filtered rows.
- **Orders**: distinct count of non-empty `order_id`; falls back to row count when order IDs are missing.
- **Units**: sum of `quantity`.
- **AOV**: `revenue / orders` (0 when there are no orders).
- **Profit**: sum of `profit` (`revenue - cost`).
- **Margin**: `profit / revenue` as a fraction (0 when revenue is 0). Margin delta is reported in percentage points.
- **Discount rate**: revenue-weighted mean discount (`sum(discount * revenue) / sum(revenue)`).
- **Period-over-period deltas**: compare the selected date window to the immediately preceding window of equal length. The previous window ends the day before `date_from` and spans the same number of days. Deltas are `null` when the previous window has no data.
- **Trend**: aggregated by the selected granularity (`day`/`week`/`month`/`quarter`/`year`), sorted ascending; month/day/week periods are zero-filled across the selected range. Very large day/week ranges may be auto-adjusted to a coarser granularity to keep the chart readable.

## API

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/health` | Liveness/version and dataset count. |
| GET | `/api/datasets` | List datasets (newest first). |
| POST | `/api/datasets/upload` | Upload a CSV/Excel file (`file`, optional `name`, `currency`, `sheet`). |
| POST | `/api/datasets/import` | Import from SQLite/Postgres/MySQL (`name`, `kind`, `connection`, `table`, optional `query`). |
| POST | `/api/datasets/demo` | Load/return the bundled demo dataset. |
| GET | `/api/datasets/{id}` | Dataset metadata. |
| DELETE | `/api/datasets/{id}` | Delete a dataset and its rows. |
| GET | `/api/datasets/{id}/preview?limit=25` | Preview rows. |
| GET | `/api/datasets/{id}/filters` | Filter option lists (date bounds, regions, categories, channels, segments, products). |
| GET | `/api/datasets/{id}/export?...` | Download filtered rows as CSV. |
| POST | `/api/datasets/{id}/query` | Full dashboard payload for one filter state. |

See [docs/API.md](docs/API.md) for request/response examples and error codes.

## Project structure

```text
thiranex-intern-project/
  app/
    analytics.py            # query/filter/aggregation for KPIs, charts, insights, table
    config.py               # paths/constants (frozen)
    db.py                   # SQLite storage helpers (frozen)
    ingest.py               # file/db import + normalisation (owned by ingest agent)
    main.py                 # FastAPI app, /api health, static frontend mount
    models.py               # Pydantic request/response models (frozen)
    routers/
      analytics.py          # POST /api/datasets/{id}/query
      datasets.py           # list/upload/import/demo/get/delete/preview/filters
      export.py             # GET /api/datasets/{id}/export
  data/
    sample/                 # generated demo CSV/XLSX (runtime)
    sales.db                # local SQLite database (runtime)
  docs/
    API.md
    ARCHITECTURE.md
    DATA-DICTIONARY.md
    USER-GUIDE.md
    screenshots/
  scripts/
    generate_sample_data.py # deterministic demo dataset generator
  tests/
    conftest.py
    test_api.py
    test_analytics.py       # analytics tests (owned by analytics agent)
    test_ingest.py          # ingest tests (owned by ingest agent)
  web/
    index.html
    css/styles.css
    js/
      api.js
      format.js
      state.js
      filters.js
      charts.js
      table.js
      insights.js
      app.js
    vendor/
      echarts.min.js
  requirements.txt
  run.ps1
  run.sh
```

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

Focused runs:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_api.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_analytics.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_ingest.py -q
```

The test suite uses a temporary `TNX_DATA_DIR` (set in `tests/conftest.py`) so it does not touch `data/sales.db`. API tests cover health/list/get, 404s, preview/filter options, full query payload, filtered query, export CSV, upload round-trip, invalid extension, SQLite import, and demo idempotency.

## Design decisions / trade-offs

- **No frontend build step**: plain HTML/CSS/JS + vendored ECharts keeps the app easy to run offline and review.
- **SQLite for storage**: one local `data/sales.db` file stores dataset metadata and one normalised table per imported dataset (`ds_<id>`). Simple to run locally with no service dependency.
- **Server-side aggregation**: filtering and aggregation happen in Python/pandas over the selected dataset; the browser renders the returned payload.
- **Single query payload**: `POST /api/datasets/{id}/query` returns KPIs, trend, breakdowns, heatmap, insights, and table rows in one response so the UI can refresh from one request.
- **Pure-Python dependencies where needed**: DB connectors are `pg8000`/`PyMySQL` (pure Python). The environment blocks compiled extension wheels (`.pyd` DLL load), so avoid adding dependencies that require compiled extensions.
- **pandas 3 compatibility**: code avoids removed APIs such as `DataFrame.applymap`, `df.append`, `iteritems`, `inplace` chained assignment patterns, and `errors="ignore"` datetime parsing.

## Limitations & next steps

- Single-user local app; no authentication or multi-user access control.
- Aggregation runs in-process; very large datasets would benefit from warehouse-side push-down.
- Imported rows are stored in local SQLite; there is no scheduled refresh from external sources.
- No forecasting/anomaly detection model; insights are deterministic rules over the current filtered data.
- Next steps: saved views, auth/roles, scheduled imports, warehouse push-down SQL aggregation, forecasting, and deployment packaging.