# CONTRACT — Thiranex Sales & Revenue Analysis Dashboard

**READ THIS FIRST. This file is frozen. Do not invent APIs, element IDs, or file names that are not here.**

Stack: Python 3.12 + FastAPI + pandas + SQLite, and a **build-free** frontend
(plain HTML/CSS/JS + ECharts vendored at `web/vendor/echarts.min.js`).
No npm, no bundler, no CDN at runtime. Must work fully offline.

## Directory layout (file ownership)

```
thiranex-intern-project/
  CONTRACT.md                  (frozen - orchestrator only)
  README.md                    (A8)
  requirements.txt             (orchestrator)
  .gitignore                   (orchestrator)
  run.ps1 / run.sh             (A8)
  app/
    __init__.py                (orchestrator)
    config.py                  (orchestrator - FROZEN)
    db.py                      (orchestrator - FROZEN)
    models.py                  (orchestrator - FROZEN)
    ingest.py                  (A1)
    analytics.py               (A2)
    routers/__init__.py        (A3)
    routers/datasets.py        (A3)
    routers/analytics.py       (A3)
    routers/export.py          (A3)
    main.py                    (A3)
  scripts/
    generate_sample_data.py    (A7)
  web/
    index.html                 (A4)
    css/styles.css             (A4)
    js/api.js                  (A5)
    js/format.js               (A5)
    js/state.js                (A5)
    js/filters.js              (A5)
    js/charts.js               (A6)
    js/table.js                (A6)
    js/insights.js             (A6)
    js/app.js                  (A5)
    vendor/echarts.min.js      (orchestrator)
  data/                        (generated at runtime, gitignored except data/sample/)
  tests/
    conftest.py                (orchestrator)
    test_ingest.py             (A1)
    test_analytics.py          (A2)
    test_api.py                (A3)
docs/                          (A8)
```

Nobody edits a file they do not own. If you need a change in a frozen file,
report it in your final message instead of editing it.

## Canonical dataset schema

Every imported dataset is normalised to these columns (snake_case):

| column          | type   | required | notes |
|-----------------|--------|----------|-------|
| `order_date`    | date   | YES      | parsed from any common date format |
| `product`       | str    | YES      | product / item name |
| `revenue`       | float  | YES*     | *derived as `quantity*unit_price*(1-discount)` when absent |
| `quantity`      | int    | no       | default 1 |
| `unit_price`    | float  | no       | derived `revenue/quantity` when absent |
| `discount`      | float  | no       | 0..1 fraction, default 0 |
| `cost`          | float  | no       | default `revenue * 0.6` |
| `profit`        | float  | no       | derived `revenue - cost` |
| `order_id`      | str    | no       | synthesised as `ROW-####` when absent |
| `customer_id`   | str    | no       | may be null |
| `customer_name` | str    | no       | may be null |
| `category`      | str    | no       | default `"Uncategorised"` |
| `region`        | str    | no       | default `"Unspecified"` |
| `channel`       | str    | no       | default `"Unspecified"` |
| `segment`       | str    | no       | default `"Unspecified"` |

Column mapping must be **case/space/underscore insensitive** and accept aliases
(e.g. `Order Date`, `date`, `OrderDate`; `Sales`, `Amount`, `Total`, `Revenue`;
`Qty`, `Units`, `Quantity`). Unknown columns are dropped with a warning in the
ingest report.

## Storage contract (`app/db.py`)

One SQLite file at `data/sales.db`. Metadata table:

```sql
CREATE TABLE datasets (
  id TEXT PRIMARY KEY,          -- 8-char hex slug
  name TEXT NOT NULL,
  table_name TEXT NOT NULL,     -- "ds_<id>"
  row_count INTEGER NOT NULL,
  date_min TEXT,                -- ISO date
  date_max TEXT,
  currency TEXT DEFAULT 'INR',
  source TEXT,                  -- "csv" | "excel" | "sqlite" | "postgres" | "mysql" | "demo"
  columns_json TEXT,            -- JSON array of canonical column names present
  created_at TEXT               -- ISO 8601 UTC
)
```

Rows live in `ds_<id>` tables with exactly the canonical columns above.
`db.py` exposes: `init_db()`, `get_conn()` (context manager, `row_factory=sqlite3.Row`),
`data_dir()`, `DB_PATH`.

## API contract (exact routes and payloads)

Base `/api`. All errors: `{"detail": "message"}` with 4xx/5xx.

* `GET /api/health` -> `{"status":"ok","version":"1.0.0","datasets":2}`
* `GET /api/datasets` -> `{"datasets":[DatasetMeta...]}` sorted newest first
* `POST /api/datasets/upload` multipart field `file` (.csv/.xlsx/.xls) + optional form fields
  `name`, `currency`, `sheet` -> `DatasetMeta`
* `POST /api/datasets/import` JSON `{"name":str,"kind":"sqlite|postgres|mysql","connection":str,"table":str,"query":str|null}` -> `DatasetMeta`
* `POST /api/datasets/demo` -> `DatasetMeta` (loads `data/sample/sales_2024_2025.csv`; regenerates if missing)
* `GET /api/datasets/{id}` -> `DatasetMeta`
* `DELETE /api/datasets/{id}` -> `{"deleted":true,"id":...}`
* `GET /api/datasets/{id}/preview?limit=25` -> `{"columns":[str],"rows":[[...]],"row_count":int}`
* `GET /api/datasets/{id}/filters` -> `{"date_min","date_max","regions":[],"categories":[],"channels":[],"segments":[],"products":[]}` (products capped at 200, alphabetically)
* `GET /api/datasets/{id}/export?...filters` -> `text/csv` download of filtered rows
  (UTF-8 BOM, `Content-Disposition: attachment`). Filters are passed as **repeated
  query params**: `date_from`, `date_to`, `regions`, `categories`, `channels`,
  `segments`, `products`, `search`, `granularity`.
* `POST /api/datasets/{id}/query` -> **the whole dashboard payload in one call**

`DatasetMeta`:
```json
{"id":"a1b2c3d4","name":"...","row_count":12000,"date_min":"2024-01-01",
 "date_max":"2025-12-31","currency":"INR","source":"csv",
 "columns":["order_date",...],"created_at":"2026-12-12T10:00:00Z"}
```

### `POST /api/datasets/{id}/query` request

All fields optional:
```json
{"date_from":"2024-01-01","date_to":"2025-12-31",
 "regions":["North"],"categories":[],"channels":[],"segments":[],
 "products":[],"search":"",
 "granularity":"month"}      // day|week|month|quarter|year
```
Empty list / absent = no filter (ALL). `search` = case-insensitive substring on
`product` or `customer_name`.

### `POST /api/datasets/{id}/query` response

```json
{
 "row_count": 11842,
 "filters": {"date_from":"...","date_to":"...","granularity":"month", "...echo...":[]},
 "kpis": {
   "revenue": 0.0, "orders": 0, "units": 0, "aov": 0.0, "profit": 0.0,
   "margin": 0.0, "customers": 0, "discount_rate": 0.0,
   "deltas": {"revenue": 12.4, "orders": -3.1, "aov": 5.0, "profit": 8.2, "margin": 0.4, "units": 2.0}
 },
 "trend": [{"period":"2024-01","revenue":0.0,"orders":0,"profit":0.0}],
 "top_products": [{"product":"...","revenue":0.0,"units":0,"orders":0,"profit":0.0,"margin":0.0,"share":0.0}],
 "categories": [{"label":"...","revenue":0.0,"orders":0,"units":0,"share":0.0}],
 "regions":    [{"label":"...","revenue":0.0,"orders":0,"units":0,"share":0.0}],
 "channels":   [{"label":"...","revenue":0.0,"orders":0,"units":0,"share":0.0}],
 "segments":   [{"label":"...","revenue":0.0,"orders":0,"units":0,"share":0.0}],
 "weekday": [{"label":"Mon","revenue":0.0,"orders":0}],
 "pareto": [{"product":"...","revenue":0.0,"cumulative_pct":0.0}],
 "heatmap": {"x":["2024-01",...],"y":["catA",...],"data":[[0,1,123.45],...]},
 "insights": [{"tone":"good|warn|bad|info","title":"...","body":"..."}],
 "table": {"columns":["order_date","order_id","product","category","region","channel","quantity","revenue","profit"],
           "rows":[[...]], "total": 11842}
}
```

Rules:
* `kpis.deltas.*` = % change vs the immediately preceding window of equal length
  (`null` when the previous window has no data). `margin` delta is in **points**.
* `trend` periods are ISO strings: `YYYY-MM-DD` (day/week start), `YYYY-MM`
  (month), `YYYY-Qn` (quarter), `YYYY` (year). Sorted ascending, no gaps for months.
* `share` values are fractions 0..1.
* `weekday` always 7 entries Mon..Sun.
* `heatmap` = revenue by period x category, top 8 categories, last 12 periods.
* `table` = first 200 filtered rows sorted by `order_date` desc.
* Numbers rounded: money 2dp, shares/margins 4dp, `margin`/`discount_rate` as
  fractions (0.42 = 42%).
* `insights` = 4..6 rule-based strings computed from the data (fastest growing
  month, best product, discount leakage, concentration/risk, weakest region).
  No LLM.

## Frontend contract

`web/index.html` loads, in order: `vendor/echarts.min.js`, then
`js/format.js`, `js/api.js`, `js/state.js`, `js/charts.js`, `js/table.js`,
`js/insights.js`, `js/filters.js`, `js/app.js`. Scripts are classic
(no ES modules, no bundler) and talk through these globals:

```
window.TNX = {
  api,        // js/api.js
  fmt,        // js/format.js
  state,      // js/state.js   (central store: dataset, filters, payload, view)
  charts,     // js/charts.js  -> charts.renderAll(payload, state)
  table,      // js/table.js   -> table.render(payload, state)
  insights,   // js/insights.js
  filters,    // js/filters.js
}
```

Required element IDs (A4 must create exactly these, A5/A6 must query exactly these):

| id | purpose |
|----|---------|
| `#app` | shell root |
| `#datasetSelect` | dataset `<select>` |
| `#btnUpload` | opens upload modal |
| `#btnDemo` | loads demo dataset |
| `#btnExport` | exports filtered CSV |
| `#btnTheme` | light/dark toggle |
| `#uploadModal`, `#uploadForm`, `#uploadFile`, `#uploadName`, `#uploadDrop`, `#uploadClose`, `#uploadStatus` | upload UI |
| `#dateFrom`, `#dateTo` | date inputs |
| `#datePresets` | container of preset buttons `.preset[data-days]` |
| `#granularity` | seg control `.gran[data-gran]` |
| `#productSearch` | product/customer search input |
| `#filterRegions`, `#filterCategories`, `#filterChannels`, `#filterSegments` | multi-select dropdown containers |
| `#btnResetFilters` | reset |
| `#filterSummary` | "12,480 of 12,000 rows" style summary |
| `#kpiGrid` | KPI cards container |
| `#chartTrend`, `#chartCategory`, `#chartProducts`, `#chartRegion`, `#chartChannel`, `#chartWeekday`, `#chartPareto`, `#chartHeatmap` | chart divs |
| `#insightsList` | insights |
| `#tableHead`, `#tableBody`, `#tableInfo`, `#tablePrev`, `#tableNext`, `#tableSearch` | data table |
| `#loading` | overlay |
| `#toast` | toast container |
| `#emptyState` | shown when no dataset |

CSS tokens (A4 must define these as CSS custom properties on `:root` and
`[data-theme="light"]`):

```
--bg #0B0F14 | --bg-soft #0F151D | --panel #121821 | --panel-2 #172029
--border #1E2733 | --text #E6EDF5 | --muted #8B9AAB
--accent #4F8CFF | --accent-2 #22D3EE | --good #34D399 | --bad #F87171 | --warn #FBBF24
--radius 14px | --shadow 0 10px 30px rgba(0,0,0,.35)
```
Light theme overrides: `--bg #F5F7FB | --bg-soft #EEF2F8 | --panel #FFFFFF |
--panel-2 #F7F9FC | --border #DCE3EE | --text #0F172A | --muted #5A6B80`.

Chart palette (use in this order): `#4F8CFF #22D3EE #34D399 #FBBF24 #A78BFA
#F87171 #60A5FA #F472B6`.

## Frozen backend function signatures

`app/ingest.py` (A1) — everything A3 is allowed to call:

```python
class IngestError(Exception): ...

def ingest_file(data: bytes, filename: str, name: str | None = None,
                currency: str = "INR", sheet: str | None = None) -> DatasetMeta
def ingest_database(req: ImportRequest) -> DatasetMeta
def load_demo_dataset() -> DatasetMeta          # uses data/sample/sales_2024_2025.csv
def list_datasets() -> list[DatasetMeta]
def get_dataset(dataset_id: str) -> DatasetMeta  # raises IngestError if unknown
def delete_dataset(dataset_id: str) -> None      # raises IngestError if unknown
def preview_dataset(dataset_id: str, limit: int = 25) -> Preview
def filter_options(dataset_id: str) -> FilterOptions
def table_name_for(dataset_id: str) -> str
```

`app/analytics.py` (A2):

```python
def query_dataset(dataset_id: str, req: QueryRequest) -> dict
    # returns a dict that validates against models.QueryResponse
def export_rows(dataset_id: str, req: QueryRequest) -> tuple[list[str], list[list]]
```

Both modules raise `IngestError` for unknown datasets. Tests: `tests/test_ingest.py`,
`tests/test_analytics.py`, `tests/test_api.py`. Run with
`.venv\Scripts\python.exe -m pytest tests -q` from the project root.

**Environment fact:** compiled wheels are blocked by an Application Control policy
(`ImportError: DLL load failed ... blocked`). Never add a dependency that needs a
compiled extension. SQLAlchemy is NOT available; `pg8000` (Postgres) and `pymysql`
(MySQL) are pure-python and already installed.

**pandas is 3.1.2.** `DataFrame.applymap`, `df.append`, `iteritems`, `inplace`
chained assignment patterns and `pd.to_datetime(..., errors="ignore")` are gone.
Use `.map`, `pd.concat`, `.convert_dtypes()`.

## Frontend module signatures (exact)

```js
// js/api.js
TNX.api = {
  health(), listDatasets(), getDataset(id), deleteDataset(id),
  upload(file, name), importDb(body), loadDemo(),
  filters(id), query(id, body), exportUrl(id, body),   // exportUrl returns a string
};

// js/format.js
TNX.fmt = {
  money(v, currency), compact(v, currency), int(v), pct(v, dp),
  delta(v), date(iso), escapeHtml(s), debounce(fn, ms), clamp(v, lo, hi),
};

// js/state.js
TNX.state = {
  get(),                       // {datasets, dataset, filters, payload, theme}
  set(patch), subscribe(fn),   // fn(state) on every change
  setFilters(patch), resetFilters(),
};

// js/charts.js
TNX.charts = { renderAll(payload, state), destroyAll(), resizeAll() };

// js/table.js
TNX.table = { render(payload, state), setSearch(text), destroy() };

// js/insights.js
TNX.insights = { render(payload, state) };
```

`TNX.charts.renderAll` renders `#kpiGrid` **and** all eight chart divs.
Chart modules read the current theme from `document.documentElement.dataset.theme`
(`"dark"` default, `"light"` when toggled) and must be re-renderable any number of
times (dispose previous ECharts instances).

## Definition of done (per agent)

* `python -m pytest tests -q` passes for the tests you own.
* `dart`/`npm` do not exist here — do not introduce new toolchains.
* No file outside your ownership list is edited.
* Every public function has a short docstring; no dead code; no TODOs shipped.
* Report back: files created, how you verified, and anything the orchestrator
  must wire.
