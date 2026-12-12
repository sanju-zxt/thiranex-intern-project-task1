#!/usr/bin/env python3
"""End-to-end smoke test for the Thiranex dashboard.

Walks the exact HTTP surface described in CONTRACT.md — health, dataset list,
demo ingest, filters, the single-call dashboard query, the CSV export and the
static page — and asserts the response *shapes* the frontend depends on.

Deliberately free of pytest/requests: only the Python standard library is used,
so it runs on any machine (CI runner, container, laptop) with Python 3.9+.

    python scripts/smoke_test.py --base-url http://127.0.0.1:8000

Prints one PASS/FAIL line per check with its timing and exits 1 on any failure.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# Top-level keys CONTRACT.md guarantees for POST /api/datasets/{id}/query.
QUERY_KEYS = (
    "row_count",
    "filters",
    "kpis",
    "trend",
    "top_products",
    "categories",
    "regions",
    "channels",
    "segments",
    "weekday",
    "pareto",
    "heatmap",
    "insights",
    "table",
)
KPI_KEYS = (
    "revenue",
    "orders",
    "units",
    "aov",
    "profit",
    "margin",
    "customers",
    "discount_rate",
    "deltas",
)
DELTA_KEYS = ("revenue", "orders", "units", "aov", "profit", "margin")
BREAKDOWN_KEYS = ("label", "revenue", "orders", "units", "share")
PRODUCT_KEYS = ("product", "revenue", "units", "orders", "profit", "margin", "share")
TREND_KEYS = ("period", "revenue", "orders", "profit")
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
TONES = ("good", "warn", "bad", "info")

# ISO period strings by granularity (CONTRACT.md: trend periods).
PERIOD_PATTERNS = {
    "day": re.compile(r"^\d{4}-\d{2}-\d{2}$"),
    "week": re.compile(r"^\d{4}-\d{2}-\d{2}$"),
    "month": re.compile(r"^\d{4}-\d{2}$"),
    "quarter": re.compile(r"^\d{4}-Q[1-4]$"),
    "year": re.compile(r"^\d{4}$"),
}


class SmokeError(RuntimeError):
    """Transport-level failure: nothing else can be checked after this."""


class Response:
    """A minimal HTTP response: status, headers, raw body, elapsed seconds."""

    __slots__ = ("status", "headers", "body", "elapsed")

    def __init__(self, status: int, headers: dict, body: bytes, elapsed: float):
        self.status = status
        self.headers = headers
        self.body = body
        self.elapsed = elapsed

    def json(self):
        """Decode the body as JSON (raises ValueError when it is not JSON)."""
        return json.loads(self.body.decode("utf-8"))

    def text(self) -> str:
        """Decode the body leniently for HTML/CSV/error-message assertions."""
        return self.body.decode("utf-8-sig", "replace")

    def header(self, name: str) -> str:
        """Case-insensitive response header lookup."""
        return self.headers.get(name.lower(), "")

    def detail(self) -> str:
        """Short, printable diagnostic for error bodies."""
        return " ".join(self.text().split())[:220]


class Smoke:
    """Request helper plus PASS/FAIL bookkeeping and reporting."""

    def __init__(self, base_url: str, timeout: float) -> None:
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self.passed = 0
        self.failed = 0
        self.failures: list[str] = []
        self.started = time.perf_counter()

    # ------------------------------------------------------------------ report
    def _line(self, status: str, name: str, detail: str, elapsed: float) -> None:
        suffix = f" :: {detail}" if detail else ""
        print(f"{status:<4} [{elapsed * 1000:8.1f} ms] {name}{suffix}")

    def ok(self, name: str, detail: str = "", elapsed: float = 0.0) -> bool:
        """Record a passing check."""
        self.passed += 1
        self._line("PASS", name, detail, elapsed)
        return True

    def fail(self, name: str, detail: str = "", elapsed: float = 0.0) -> bool:
        """Record a failing check (collected for the final summary)."""
        self.failed += 1
        self.failures.append(f"{name}{f' :: {detail}' if detail else ''}")
        self._line("FAIL", name, detail, elapsed)
        return False

    def check(self, condition, name: str, detail: str = "", elapsed: float = 0.0) -> bool:
        """Report `condition` as PASS/FAIL under `name`."""
        return self.ok(name, detail, elapsed) if condition else self.fail(name, detail, elapsed)

    # ------------------------------------------------------------------ http
    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        headers: dict | None = None,
    ) -> Response:
        """Perform one HTTP call, returning 4xx/5xx as responses, not exceptions."""
        url = f"{self.base}{path}"
        data = None
        hdrs = {"Accept": "application/json, text/html;q=0.9, */*;q=0.8"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if headers:
            hdrs.update(headers)
        request = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                payload = resp.read()
                return Response(resp.status, _headers(resp.headers), payload, time.perf_counter() - started)
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            return Response(exc.code, _headers(exc.headers), payload, time.perf_counter() - started)
        except (urllib.error.URLError, OSError) as exc:
            raise SmokeError(f"{method} {url} could not be reached: {exc}") from exc

    def wait_until_up(self, seconds: float) -> None:
        """Poll /api/health until the server answers (or give up loudly)."""
        if seconds <= 0:
            return
        deadline = time.perf_counter() + seconds
        print(f"waiting up to {seconds:.0f}s for {self.base}/api/health ...")
        attempt = 0
        while time.perf_counter() < deadline:
            attempt += 1
            try:
                resp = self.request("GET", "/api/health")
            except SmokeError:
                time.sleep(1.0)
                continue
            if resp.status == 200:
                print(f"server up after {attempt} probe(s)")
                return
            time.sleep(1.0)
        raise SmokeError(f"/api/health still not answering after {seconds:.0f}s")


def _headers(raw) -> dict:
    """Lower-case every response header name so lookups are predictable."""
    return {str(k).lower(): str(v) for k, v in raw.items()}


def _missing(mapping, keys) -> list[str]:
    """Keys absent from a mapping (works for dicts, not lists)."""
    return [key for key in keys if key not in mapping]


def _is_num(value) -> bool:
    """True for int/float but not bool (JSON true is not a number)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_iso_date(value) -> bool:
    """Loose YYYY-MM-DD check, used for date_min/date_max echoes."""
    return isinstance(value, str) and PERIOD_PATTERNS["day"].match(value) is not None


def _pct(gap: float, label: str, base: float) -> str:
    """Format an absolute + relative error for diagnostics."""
    relative = gap / abs(base) if base else 0.0
    return f"{label} {gap:.4g} = {relative:.2e} relative"


# ---------------------------------------------------------------------- checks
def check_health(smoke: Smoke) -> None:
    """GET /api/health must answer ok with a version and a dataset count."""
    resp = smoke.request("GET", "/api/health")
    try:
        body = resp.json()
    except ValueError:
        smoke.fail("health: JSON body", f"status {resp.status}, body {resp.detail()!r}", resp.elapsed)
        return
    problems = []
    if resp.status != 200:
        problems.append(f"status {resp.status}")
    if body.get("status") != "ok":
        problems.append(f"status={body.get('status')!r}")
    if not isinstance(body.get("version"), str) or not body.get("version"):
        problems.append(f"version={body.get('version')!r}")
    if not isinstance(body.get("datasets"), int):
        problems.append(f"datasets={body.get('datasets')!r}")
    smoke.check(
        not problems,
        "health: GET /api/health",
        "; ".join(problems) or f"version={body.get('version')} datasets={body.get('datasets')}",
        resp.elapsed,
    )


def check_dataset_list(smoke: Smoke) -> list[dict]:
    """GET /api/datasets must return {"datasets": [...]} newest first."""
    resp = smoke.request("GET", "/api/datasets")
    try:
        body = resp.json()
    except ValueError:
        smoke.fail("datasets: JSON body", f"status {resp.status}, body {resp.detail()!r}", resp.elapsed)
        return []
    datasets = body.get("datasets")
    if resp.status != 200 or not isinstance(datasets, list):
        smoke.fail(
            "datasets: GET /api/datasets",
            f"status {resp.status}, datasets={type(datasets).__name__}",
            resp.elapsed,
        )
        return []

    problems = []
    for item in datasets:
        if not isinstance(item, dict):
            problems.append("non-object entry")
            break
        for key in ("id", "name", "row_count"):
            if key not in item:
                problems.append(f"entry missing {key!r}")
                break
    stamps = [item.get("created_at") for item in datasets if isinstance(item, dict)]
    if len(stamps) == len(datasets) and all(isinstance(s, str) and s for s in stamps):
        if stamps != sorted(stamps, reverse=True):
            problems.append("not sorted newest first")
    smoke.check(
        not problems,
        "datasets: GET /api/datasets",
        "; ".join(problems) or f"{len(datasets)} dataset(s)",
        resp.elapsed,
    )
    return [d for d in datasets if isinstance(d, dict)]


def check_demo(smoke: Smoke) -> dict | None:
    """POST /api/datasets/demo must return a DatasetMeta for a real dataset."""
    resp = smoke.request("POST", "/api/datasets/demo")
    try:
        meta = resp.json()
    except ValueError:
        smoke.fail("demo: JSON body", f"status {resp.status}, body {resp.detail()!r}", resp.elapsed)
        return None
    problems = []
    if resp.status not in (200, 201):
        problems.append(f"status {resp.status} ({resp.detail()})")
    if not isinstance(meta, dict):
        problems.append(f"body is {type(meta).__name__}")
        smoke.fail("demo: POST /api/datasets/demo", "; ".join(problems), resp.elapsed)
        return None
    for key in ("id", "name", "row_count", "currency", "source", "columns"):
        if key not in meta:
            problems.append(f"missing {key!r}")
    if not isinstance(meta.get("row_count"), int) or meta.get("row_count", 0) <= 0:
        problems.append(f"row_count={meta.get('row_count')!r}")
    if not meta.get("id"):
        problems.append("empty id")
    if not _is_iso_date(meta.get("date_min")) or not _is_iso_date(meta.get("date_max")):
        problems.append(f"date_min/date_max={meta.get('date_min')!r}/{meta.get('date_max')!r}")
    if not isinstance(meta.get("columns"), list) or "revenue" not in (meta.get("columns") or []):
        problems.append("columns does not list 'revenue'")
    smoke.check(
        not problems,
        "demo: POST /api/datasets/demo",
        "; ".join(problems)
        or f"id={meta.get('id')} rows={meta.get('row_count')} {meta.get('date_min')}..{meta.get('date_max')}",
        resp.elapsed,
    )
    return meta if not problems else None


def check_meta(smoke: Smoke, dataset_id: str, expected_rows: int) -> None:
    """GET /api/datasets/{id} must match the demo metadata."""
    resp = smoke.request("GET", f"/api/datasets/{urllib.parse.quote(dataset_id)}")
    try:
        meta = resp.json()
    except ValueError:
        smoke.fail("dataset: JSON body", f"status {resp.status}, body {resp.detail()!r}", resp.elapsed)
        return
    problems = []
    if resp.status != 200:
        problems.append(f"status {resp.status}")
    if meta.get("id") != dataset_id:
        problems.append(f"id={meta.get('id')!r}")
    if meta.get("row_count") != expected_rows:
        problems.append(f"row_count={meta.get('row_count')} != {expected_rows}")
    smoke.check(
        not problems,
        "dataset: GET /api/datasets/{id}",
        "; ".join(problems) or f"row_count={meta.get('row_count')}",
        resp.elapsed,
    )


def check_missing_dataset(smoke: Smoke) -> None:
    """Unknown ids must be a clean 404 with {"detail": "..."}."""
    resp = smoke.request("GET", "/api/datasets/deadbeef")
    problems = []
    if resp.status != 404:
        problems.append(f"status {resp.status} (expected 404)")
    try:
        body = resp.json()
    except ValueError:
        body = None
        problems.append("body is not JSON")
    if isinstance(body, dict) and "detail" not in body:
        problems.append("no 'detail' key")
    smoke.check(
        not problems,
        "error shape: GET /api/datasets/deadbeef",
        "; ".join(problems) or "404 {'detail': ...}",
        resp.elapsed,
    )


def check_filters(smoke: Smoke, dataset_id: str) -> dict | None:
    """GET /filters must expose the full option lists the UI renders."""
    resp = smoke.request("GET", f"/api/datasets/{urllib.parse.quote(dataset_id)}/filters")
    try:
        body = resp.json()
    except ValueError:
        smoke.fail("filters: JSON body", f"status {resp.status}, body {resp.detail()!r}", resp.elapsed)
        return None
    if resp.status != 200 or not isinstance(body, dict):
        smoke.fail("filters: GET /filters", f"status {resp.status}", resp.elapsed)
        return None

    problems = list(_missing(body, ("date_min", "date_max", "regions", "categories",
                                    "channels", "segments", "products")))
    for key in ("regions", "categories", "channels", "segments", "products"):
        value = body.get(key)
        if not isinstance(value, list):
            problems.append(f"{key} is {type(value).__name__}")
        elif any(not isinstance(v, str) for v in value):
            problems.append(f"{key} has non-string entries")
    products = body.get("products") if isinstance(body.get("products"), list) else []
    if len(products) > 200:
        problems.append(f"products not capped (200 < {len(products)})")
    if products != sorted(products):
        problems.append("products not alphabetically sorted")
    if not _is_iso_date(body.get("date_min")) or not _is_iso_date(body.get("date_max")):
        problems.append(f"date_min/date_max={body.get('date_min')!r}/{body.get('date_max')!r}")
    if isinstance(body.get("date_min"), str) and isinstance(body.get("date_max"), str):
        if body["date_min"] > body["date_max"]:
            problems.append("date_min after date_max")
    smoke.check(
        not problems,
        "filters: GET /filters",
        "; ".join(problems)
        or "regions=%d categories=%d products=%d %s..%s"
        % (len(body.get("regions") or []), len(body.get("categories") or []),
           len(products), body.get("date_min"), body.get("date_max")),
        resp.elapsed,
    )
    return body if not problems else None


def check_query(smoke: Smoke, dataset_id: str, body: dict) -> dict | None:
    """POST /query must return the whole dashboard payload with contract shapes."""
    resp = smoke.request("POST", f"/api/datasets/{urllib.parse.quote(dataset_id)}/query", body=body)
    try:
        payload = resp.json()
    except ValueError:
        smoke.fail("query: JSON body", f"status {resp.status}, body {resp.detail()!r}", resp.elapsed)
        return None
    if resp.status != 200 or not isinstance(payload, dict):
        smoke.fail(
            "query: POST /query",
            f"status {resp.status} body {resp.detail()!r}",
            resp.elapsed,
        )
        return None

    # -- envelope ---------------------------------------------------------
    missing = _missing(payload, QUERY_KEYS)
    extra = sorted(set(payload) - set(QUERY_KEYS))
    row_count = payload.get("row_count")
    problems = []
    if missing:
        problems.append(f"missing keys {missing}")
    if not isinstance(row_count, int) or row_count <= 0:
        problems.append(f"row_count={row_count!r}")
    smoke.check(
        not problems,
        "query: envelope (14 top-level keys)",
        "; ".join(problems)
        or f"row_count={row_count}" + (f" (note: extra keys {extra})" if extra else ""),
        resp.elapsed,
    )
    if missing or not isinstance(row_count, int):
        return None

    # -- filters echo + granularity ---------------------------------------
    echo = payload.get("filters")
    problems = []
    if not isinstance(echo, dict):
        problems.append(f"filters is {type(echo).__name__}")
    else:
        if echo.get("granularity") != body["granularity"]:
            problems.append(f"granularity echo={echo.get('granularity')!r}")
        if body.get("categories") and "categories" in echo:
            if list(echo["categories"] or []) != body["categories"]:
                problems.append(f"categories echo={echo['categories']!r}")
    smoke.check(
        not problems,
        "query: filters echo",
        "; ".join(problems) or f"granularity={body['granularity']} echoed",
        resp.elapsed,
    )

    # -- kpis --------------------------------------------------------------
    kpis = payload.get("kpis") or {}
    problems = list(_missing(kpis, KPI_KEYS)) if isinstance(kpis, dict) else ["kpis is not an object"]
    if isinstance(kpis, dict) and not problems:
        for key in ("revenue", "orders", "units", "aov", "profit", "margin",
                    "customers", "discount_rate"):
            if not _is_num(kpis.get(key)):
                problems.append(f"kpis.{key}={kpis.get(key)!r} is not a number")
        if _is_num(kpis.get("revenue")) and kpis["revenue"] <= 0:
            problems.append(f"kpis.revenue={kpis['revenue']} is not > 0")
        if _is_num(kpis.get("orders")) and kpis["orders"] <= 0:
            problems.append(f"kpis.orders={kpis['orders']} is not > 0")
        for key in ("margin", "discount_rate"):
            value = kpis.get(key)
            if _is_num(value) and not -1.0 <= value <= 1.0:
                problems.append(f"kpis.{key}={value} outside 0..1")
        deltas = kpis.get("deltas")
        if not isinstance(deltas, dict):
            problems.append("kpis.deltas is not an object")
        else:
            missing_deltas = _missing(deltas, DELTA_KEYS)
            if missing_deltas:
                problems.append(f"deltas missing {missing_deltas}")
            for key, value in deltas.items():
                if value is not None and not _is_num(value):
                    problems.append(f"deltas.{key}={value!r} is neither number nor null")
    smoke.check(
        not problems,
        "query: kpis",
        "; ".join(problems)
        or "revenue=%.2f orders=%d margin=%.4f"
        % (kpis.get("revenue", 0), kpis.get("orders", 0), kpis.get("margin", 0)),
        resp.elapsed,
    )

    # -- trend -------------------------------------------------------------
    trend = payload.get("trend")
    pattern = PERIOD_PATTERNS.get(body["granularity"])
    problems = []
    if not isinstance(trend, list) or not trend:
        problems.append("trend is empty or not a list")
    else:
        for point in trend:
            if not isinstance(point, dict):
                problems.append("non-object trend point")
                break
            absent = _missing(point, TREND_KEYS)
            if absent:
                problems.append(f"trend point missing {absent}")
                break
            if pattern and not (isinstance(point["period"], str) and pattern.match(point["period"])):
                problems.append(f"period {point['period']!r} is not {body['granularity']}")
                break
        periods = [p["period"] for p in trend if isinstance(p, dict) and "period" in p]
        if periods != sorted(periods):
            problems.append("periods not sorted ascending")
        if periods and len(set(periods)) != len(periods):
            problems.append("duplicate periods")
        if not problems and _is_num(kpis.get("revenue")):
            total = sum(p["revenue"] for p in trend if _is_num(p.get("revenue")))
            gap = abs(total - kpis["revenue"])
            # 1e-6 relative, plus half a cent of 2dp rounding per trend point.
            tolerance = max(1e-6 * abs(kpis["revenue"]), 0.005 * len(trend))
            if gap > tolerance:
                problems.append(
                    "trend revenue %.2f != kpis.revenue %.2f (%s)"
                    % (total, kpis["revenue"], _pct(gap, "gap", kpis["revenue"]))
                )
    smoke.check(
        not problems,
        f"query: trend ({body['granularity']})",
        "; ".join(problems) or f"{len(trend)} periods, sum == kpis.revenue",
        resp.elapsed,
    )

    # -- top_products ------------------------------------------------------
    products = payload.get("top_products")
    problems = []
    if not isinstance(products, list) or not products:
        problems.append("top_products is empty or not a list")
    else:
        if len(products) > 10:
            problems.append(f"{len(products)} products (max 10)")
        for row in products:
            absent = _missing(row, PRODUCT_KEYS) if isinstance(row, dict) else ["<non-object>"]
            if absent:
                problems.append(f"row missing {absent}")
                break
            if not 0.0 <= row["share"] <= 1.0:
                problems.append(f"share={row['share']} outside 0..1")
                break
        if len(products) <= 10 and not problems:
            revenue = [p["revenue"] for p in products]
            if revenue != sorted(revenue, reverse=True):
                problems.append("not sorted by revenue descending")
    smoke.check(
        not problems,
        "query: top_products (<=10)",
        "; ".join(problems) or f"{len(products)} product(s)",
        resp.elapsed,
    )

    # -- breakdowns --------------------------------------------------------
    problems = []
    for key in ("categories", "regions", "channels", "segments"):
        rows = payload.get(key)
        if not isinstance(rows, list):
            problems.append(f"{key} is not a list")
            continue
        for row in rows:
            absent = _missing(row, BREAKDOWN_KEYS) if isinstance(row, dict) else ["<non-object>"]
            if absent:
                problems.append(f"{key} row missing {absent}")
                break
            if not 0.0 <= row["share"] <= 1.0:
                problems.append(f"{key}.share={row['share']} outside 0..1")
                break
        else:
            total = sum(r["share"] for r in rows)
            if rows and abs(total - 1.0) > 1e-2:
                problems.append(f"{key} shares sum to {total:.4f}")
    smoke.check(
        not problems,
        "query: breakdowns (categories/regions/channels/segments)",
        "; ".join(problems)
        or "shares sum to 1.0 in %d..%d rows"
        % (min(len(payload.get(k) or []) for k in ("categories", "regions", "channels", "segments")),
           max(len(payload.get(k) or []) for k in ("categories", "regions", "channels", "segments"))),
        resp.elapsed,
    )

    # -- weekday -----------------------------------------------------------
    weekday = payload.get("weekday")
    problems = []
    if not isinstance(weekday, list) or len(weekday) != 7:
        problems.append(f"{len(weekday) if isinstance(weekday, list) else 'n/a'} rows (need 7)")
    else:
        labels = [row.get("label") if isinstance(row, dict) else None for row in weekday]
        if tuple(labels) != WEEKDAYS:
            problems.append(f"labels {labels}")
        for row in weekday:
            if not isinstance(row, dict):
                problems.append("non-object row")
                break
            if _missing(row, ("label", "revenue", "orders")):
                problems.append("row missing label/revenue/orders")
                break
    smoke.check(
        not problems,
        "query: weekday (7 rows Mon..Sun)",
        "; ".join(problems) or "Mon..Sun present",
        resp.elapsed,
    )

    # -- pareto ------------------------------------------------------------
    pareto = payload.get("pareto")
    problems = []
    if not isinstance(pareto, list) or not pareto:
        problems.append("pareto is empty or not a list")
    else:
        for row in pareto:
            if not isinstance(row, dict) or _missing(row, ("product", "revenue", "cumulative_pct")):
                problems.append("row missing product/revenue/cumulative_pct")
                break
        values = [r.get("cumulative_pct") for r in pareto if isinstance(r, dict)]
        if len(values) == len(pareto) and all(_is_num(v) for v in values):
            if any(b < a for a, b in zip(values, values[1:])):
                problems.append("cumulative_pct is not monotonic")
    smoke.check(
        not problems,
        "query: pareto",
        "; ".join(problems) or f"{len(pareto)} row(s), cumulative monotonic",
        resp.elapsed,
    )

    # -- heatmap -----------------------------------------------------------
    heatmap = payload.get("heatmap")
    problems = []
    if not isinstance(heatmap, dict):
        problems.append("heatmap is not an object")
    else:
        x, y, cells = heatmap.get("x"), heatmap.get("y"), heatmap.get("data")
        if not isinstance(x, list) or not x:
            problems.append("heatmap.x empty")
        if not isinstance(y, list) or not y:
            problems.append("heatmap.y empty")
        elif len(y) > 8:
            problems.append(f"{len(y)} categories (max 8)")
        if not isinstance(cells, list) or not cells:
            problems.append("heatmap.data empty")
        elif isinstance(x, list) and isinstance(y, list) and x and y:
            for cell in cells:
                if not isinstance(cell, (list, tuple)) or len(cell) != 3:
                    problems.append("heatmap.data entry is not [x, y, value]")
                    break
                if not (isinstance(cell[0], int) and isinstance(cell[1], int)):
                    problems.append("heatmap.data indices are not integers")
                    break
                if not (0 <= cell[0] < len(x) and 0 <= cell[1] < len(y)):
                    problems.append(f"heatmap.data index out of range: {cell[0]},{cell[1]}")
                    break
    smoke.check(
        not problems,
        "query: heatmap",
        "; ".join(problems)
        or "x=%d y=%d cells=%d" % (len(heatmap["x"]), len(heatmap["y"]), len(heatmap["data"])),
        resp.elapsed,
    )

    # -- insights ----------------------------------------------------------
    insights = payload.get("insights")
    problems = []
    if not isinstance(insights, list) or not 4 <= len(insights) <= 6:
        problems.append(f"{len(insights) if isinstance(insights, list) else 'n/a'} insights (need 4..6)")
    else:
        for item in insights:
            if not isinstance(item, dict):
                problems.append("non-object insight")
                break
            if _missing(item, ("tone", "title", "body")):
                problems.append("insight missing tone/title/body")
                break
            if item["tone"] not in TONES:
                problems.append(f"tone={item['tone']!r} not in {TONES}")
                break
            if not str(item["title"]).strip() or not str(item["body"]).strip():
                problems.append("empty insight title/body")
                break
    smoke.check(
        not problems,
        "query: insights (4..6 rule-based)",
        "; ".join(problems) or f"{len(insights)} insight(s)",
        resp.elapsed,
    )

    # -- table -------------------------------------------------------------
    table = payload.get("table")
    problems = []
    if not isinstance(table, dict):
        problems.append("table is not an object")
    else:
        columns, rows, total = table.get("columns"), table.get("rows"), table.get("total")
        if not isinstance(columns, list) or not columns:
            problems.append("table.columns empty")
        if not isinstance(rows, list):
            problems.append("table.rows is not a list")
        elif len(rows) > 200:
            problems.append(f"{len(rows)} rows (max 200)")
        elif isinstance(columns, list) and columns:
            for row in rows:
                if not isinstance(row, (list, tuple)):
                    problems.append("table row is not a list")
                    break
                if len(row) != len(columns):
                    problems.append(f"row has {len(row)} cells for {len(columns)} columns")
                    break
        if total != row_count:
            problems.append(f"table.total={total!r} != row_count={row_count!r}")
        if isinstance(columns, list) and "revenue" not in columns:
            problems.append("table.columns lacks 'revenue'")
    smoke.check(
        not problems,
        "query: table (total == row_count)",
        "; ".join(problems)
        or f"{len(table['rows'])} of {table['total']} row(s), {len(table['columns'])} columns",
        resp.elapsed,
    )
    return payload


def check_export(smoke: Smoke, dataset_id: str, body: dict, row_count: int) -> None:
    """GET /export must return a BOM'd UTF-8 CSV of exactly the filtered rows."""
    params = {"date_from": body["date_from"], "date_to": body["date_to"], "granularity": body["granularity"]}
    if body.get("categories"):
        params["categories"] = body["categories"]
    path = f"/api/datasets/{urllib.parse.quote(dataset_id)}/export?{urllib.parse.urlencode(params, doseq=True)}"
    resp = smoke.request("GET", path)

    problems = []
    if resp.status != 200:
        problems.append(f"status {resp.status} ({resp.detail()})")
    if "text/csv" not in resp.header("content-type").lower():
        problems.append(f"content-type={resp.header('content-type')!r}")
    if "attachment" not in resp.header("content-disposition").lower():
        problems.append(f"content-disposition={resp.header('content-disposition')!r}")

    text = resp.text()
    has_bom = resp.body.startswith(b"\xef\xbb\xbf")
    if not has_bom:
        problems.append("missing UTF-8 BOM")
    rows = list(csv.reader(text.splitlines())) if text.strip() else []
    if not rows:
        problems.append("empty CSV")
    else:
        header, data = rows[0], [r for r in rows[1:] if r]
        if not header or header[0] != "order_date":
            problems.append(f"first column {header[0] if header else '<none>'!r} != 'order_date'")
        if "revenue" not in header:
            problems.append("header lacks 'revenue'")
        if len(data) != row_count:
            problems.append(f"{len(data)} data row(s) != row_count {row_count}")
    smoke.check(
        not problems,
        "export: GET /export (CSV)",
        "; ".join(problems)
        or f"{len(rows) - 1} row(s), BOM, attachment, {len(rows[0])} column(s)",
        resp.elapsed,
    )


def check_frontend(smoke: Smoke) -> None:
    """GET / must serve the dashboard shell with the two mandatory mount points."""
    resp = smoke.request("GET", "/", headers={"Accept": "text/html"})
    html = resp.text()
    problems = []
    if resp.status != 200:
        problems.append(f"status {resp.status} ({resp.detail()})")
    if "text/html" not in resp.header("content-type").lower():
        problems.append(f"content-type={resp.header('content-type')!r}")
    for element_id in ("kpiGrid", "chartTrend"):
        if not re.search(r"""id\s*=\s*["']%s["']""" % re.escape(element_id), html):
            problems.append(f'missing id="{element_id}"')
    if "echarts" not in html.lower():
        problems.append("page does not reference echarts")
    smoke.check(
        not problems,
        "frontend: GET / (index.html shell)",
        "; ".join(problems) or f'{len(html)} bytes, id="kpiGrid" + id="chartTrend" present',
        resp.elapsed,
    )


# ------------------------------------------------------------------------ main
def run(base_url: str, timeout: float, wait: float) -> int:
    """Run every check in dependency order and return a process exit code."""
    smoke = Smoke(base_url, timeout)
    print(f"Thiranex smoke test -> {smoke.base}\n")
    smoke.wait_until_up(wait)

    check_health(smoke)
    listed = check_dataset_list(smoke)
    meta = check_demo(smoke)
    if meta is None:
        print("\naborting: the demo dataset is required by every remaining check")
        return _summary(smoke)
    dataset_id = meta["id"]
    check_meta(smoke, dataset_id, meta["row_count"])

    if dataset_id not in [d.get("id") for d in listed]:
        smoke.fail("datasets: demo dataset listed", f"{dataset_id} absent from GET /api/datasets")
    else:
        smoke.ok("datasets: demo dataset listed", dataset_id)

    check_missing_dataset(smoke)
    options = check_filters(smoke, dataset_id)
    if options is None:
        print("\naborting: /filters is required to build the query body")
        return _summary(smoke)

    categories = options.get("categories") or []
    if not categories:
        smoke.fail("filters: category available", "no categories to filter on")
        return _summary(smoke)

    date_max = options["date_max"]
    date_min = options["date_min"]
    # Last complete year inside the dataset: exercises a real range, not "all".
    previous_year = f"{int(date_max[:4]) - 1:04d}{date_max[4:]}"
    query_body = {
        "date_from": max(date_min, previous_year),
        "date_to": date_max,
        "categories": [categories[0]],
        "granularity": "week",
    }
    print(
        f"\nquery body: date {query_body['date_from']}..{date_max}, "
        f"category={categories[0]!r}, granularity=week\n"
    )
    payload = check_query(smoke, dataset_id, query_body)
    if payload is None:
        print("\naborting: /query failed, export check needs its row_count")
        return _summary(smoke)

    check_export(smoke, dataset_id, query_body, payload["row_count"])
    check_frontend(smoke)
    return _summary(smoke)


def _summary(smoke: Smoke) -> int:
    """Print the totals plus a failure recap and return the exit code."""
    total = time.perf_counter() - smoke.started
    print(f"\n{smoke.passed} passed, {smoke.failed} failed in {total:.2f}s")
    if smoke.failures:
        print("\nfailed checks:")
        for item in smoke.failures:
            print(f"  - {item}")
        return 1
    print("SMOKE TEST PASS")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """CLI: --base-url, --timeout, --wait."""
    parser = argparse.ArgumentParser(
        description="End-to-end smoke test for the Thiranex dashboard API and static page."
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="server origin (default: %(default)s)")
    parser.add_argument("--timeout", type=float, default=30.0, help="per-request timeout in seconds (default: %(default)s)")
    parser.add_argument("--wait", type=float, default=0.0, help="poll /api/health for up to N seconds before starting (default: 0)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    args = parse_args(argv)
    try:
        return run(args.base_url, args.timeout, args.wait)
    except SmokeError as exc:
        print(f"\nFAIL [{0:8.1f} ms] transport :: {exc}")
        print("\nSMOKE TEST FAIL (server unreachable)")
        return 2


if __name__ == "__main__":
    sys.exit(main())
