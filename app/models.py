"""Pydantic request/response models. Frozen — the API contract in code."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

Granularity = Literal["day", "week", "month", "quarter", "year"]
InsightTone = Literal["good", "warn", "bad", "info"]


class DatasetMeta(BaseModel):
    """Metadata describing one imported dataset."""

    id: str
    name: str
    row_count: int
    date_min: str | None = None
    date_max: str | None = None
    currency: str = "INR"
    source: str = "csv"
    columns: list[str] = Field(default_factory=list)
    created_at: str | None = None


class DatasetList(BaseModel):
    datasets: list[DatasetMeta]


class Health(BaseModel):
    status: str = "ok"
    version: str
    datasets: int


class ImportRequest(BaseModel):
    """Import rows straight from an existing database."""

    name: str = Field(min_length=1, max_length=120)
    kind: Literal["sqlite", "postgres", "mysql"] = "sqlite"
    connection: str = Field(min_length=1, description="SQLite path or SQLAlchemy URL")
    table: str = Field(min_length=1)
    query: str | None = None


class Preview(BaseModel):
    columns: list[str]
    rows: list[list[Any]]
    row_count: int


class DeleteResult(BaseModel):
    deleted: bool = True
    id: str


class FilterOptions(BaseModel):
    date_min: str | None = None
    date_max: str | None = None
    regions: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    channels: list[str] = Field(default_factory=list)
    segments: list[str] = Field(default_factory=list)
    products: list[str] = Field(default_factory=list)


class QueryRequest(BaseModel):
    """Dashboard filter + granularity envelope."""

    date_from: str | None = None
    date_to: str | None = None
    regions: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    channels: list[str] = Field(default_factory=list)
    segments: list[str] = Field(default_factory=list)
    products: list[str] = Field(default_factory=list)
    search: str = ""
    granularity: Granularity = "month"

    @field_validator("date_from", "date_to")
    @classmethod
    def _iso_date(cls, value: str | None) -> str | None:
        if value in (None, ""):
            return None
        return str(value)[:10]


class KpiDeltas(BaseModel):
    revenue: float | None = None
    orders: float | None = None
    units: float | None = None
    aov: float | None = None
    profit: float | None = None
    margin: float | None = None


class Kpis(BaseModel):
    revenue: float = 0.0
    orders: int = 0
    units: int = 0
    aov: float = 0.0
    profit: float = 0.0
    margin: float = 0.0
    customers: int = 0
    discount_rate: float = 0.0
    deltas: KpiDeltas = Field(default_factory=KpiDeltas)


class TrendPoint(BaseModel):
    period: str
    revenue: float
    orders: int
    profit: float


class ProductRow(BaseModel):
    product: str
    revenue: float
    units: int
    orders: int
    profit: float
    margin: float
    share: float


class BreakdownRow(BaseModel):
    label: str
    revenue: float
    orders: int
    units: int
    share: float


class WeekdayRow(BaseModel):
    label: str
    revenue: float
    orders: int


class ParetoRow(BaseModel):
    product: str
    revenue: float
    cumulative_pct: float


class Heatmap(BaseModel):
    x: list[str] = Field(default_factory=list)
    y: list[str] = Field(default_factory=list)
    data: list[list[Any]] = Field(default_factory=list)


class Insight(BaseModel):
    tone: InsightTone = "info"
    title: str
    body: str


class TableBlock(BaseModel):
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    total: int = 0


class QueryResponse(BaseModel):
    """Everything the dashboard needs for one filter combination."""

    row_count: int
    filters: dict[str, Any]
    kpis: Kpis
    trend: list[TrendPoint]
    top_products: list[ProductRow]
    categories: list[BreakdownRow]
    regions: list[BreakdownRow]
    channels: list[BreakdownRow]
    segments: list[BreakdownRow]
    weekday: list[WeekdayRow]
    pareto: list[ParetoRow]
    heatmap: Heatmap
    insights: list[Insight]
    table: TableBlock
