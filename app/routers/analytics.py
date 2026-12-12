"""Dashboard analytics endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .. import analytics, ingest
from ..models import QueryRequest, QueryResponse

router = APIRouter(prefix="/datasets", tags=["analytics"])


@router.post("/{dataset_id}/query", response_model=QueryResponse)
def query_dataset(dataset_id: str, req: QueryRequest) -> QueryResponse:
    """Return every KPI, chart series and table row for one filter combination."""
    try:
        payload = analytics.query_dataset(dataset_id, req)
    except ingest.IngestError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return QueryResponse.model_validate(payload)
