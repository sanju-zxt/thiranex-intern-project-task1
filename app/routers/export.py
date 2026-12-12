"""Filtered CSV export (browser-friendly GET so it can be a plain link)."""

from __future__ import annotations

import csv
import io
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from .. import analytics, ingest
from ..models import Granularity, QueryRequest

router = APIRouter(prefix="/datasets", tags=["export"])


@router.get("/{dataset_id}/export")
def export_dataset(
    dataset_id: str,
    date_from: str | None = None,
    date_to: str | None = None,
    regions: list[str] = Query(default_factory=list),
    categories: list[str] = Query(default_factory=list),
    channels: list[str] = Query(default_factory=list),
    segments: list[str] = Query(default_factory=list),
    products: list[str] = Query(default_factory=list),
    search: str = "",
    granularity: Granularity = "month",
) -> Response:
    """Download the filtered rows as UTF-8 CSV (Excel friendly BOM)."""
    req = QueryRequest(
        date_from=date_from,
        date_to=date_to,
        regions=regions,
        categories=categories,
        channels=channels,
        segments=segments,
        products=products,
        search=search,
        granularity=granularity,
    )
    try:
        columns, rows = analytics.export_rows(dataset_id, req)
    except ingest.IngestError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows(rows)

    try:
        meta = ingest.get_dataset(dataset_id)
        label = meta.name
    except ingest.IngestError:
        label = dataset_id
    filename = f"{label.replace(' ', '_')[:60]}_filtered.csv"
    return Response(
        content="\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "Cache-Control": "no-store",
        },
    )
