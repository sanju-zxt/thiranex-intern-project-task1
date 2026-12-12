"""Dataset lifecycle endpoints: upload, database import, demo, preview."""

from __future__ import annotations

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from .. import ingest
from ..config import MAX_UPLOAD_BYTES
from ..models import (
    DatasetList,
    DatasetMeta,
    DeleteResult,
    FilterOptions,
    ImportRequest,
    Preview,
)

router = APIRouter(prefix="/datasets", tags=["datasets"])

_EXTENSIONS = (".csv", ".xlsx", ".xls")


def _bad_request(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("", response_model=DatasetList)
def list_datasets() -> DatasetList:
    """List every imported dataset, newest first."""
    return DatasetList(datasets=ingest.list_datasets())


@router.post("/upload", response_model=DatasetMeta, status_code=201)
async def upload_dataset(
    file: UploadFile = File(...),
    name: str | None = Form(None),
    currency: str = Form("INR"),
    sheet: str | None = Form(None),
) -> DatasetMeta:
    """Import a CSV/Excel file as a new dataset."""
    filename = file.filename or "upload.csv"
    if not filename.lower().endswith(_EXTENSIONS):
        raise HTTPException(400, "Only .csv, .xlsx and .xls files are supported")

    data = await file.read()
    if not data:
        raise HTTPException(400, "The uploaded file is empty")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            413, f"File is larger than the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit"
        )

    try:
        return ingest.ingest_file(
            data,
            filename=filename,
            name=(name or "").strip() or None,
            currency=currency or "INR",
            sheet=sheet or None,
        )
    except ingest.IngestError as exc:
        raise _bad_request(exc) from exc
    finally:
        await file.close()


@router.post("/import", response_model=DatasetMeta, status_code=201)
def import_dataset(req: ImportRequest) -> DatasetMeta:
    """Import rows from an existing SQLite/Postgres/MySQL database."""
    try:
        return ingest.ingest_database(req)
    except ingest.IngestError as exc:
        raise _bad_request(exc) from exc


@router.post("/demo", response_model=DatasetMeta)
def load_demo() -> DatasetMeta:
    """Load (or return) the bundled 2024-25 demo dataset."""
    try:
        return ingest.load_demo_dataset()
    except ingest.IngestError as exc:
        raise HTTPException(500, str(exc)) from exc


@router.get("/{dataset_id}", response_model=DatasetMeta)
def get_dataset(dataset_id: str) -> DatasetMeta:
    """Return metadata for one dataset."""
    try:
        return ingest.get_dataset(dataset_id)
    except ingest.IngestError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/{dataset_id}", response_model=DeleteResult)
def delete_dataset(dataset_id: str) -> DeleteResult:
    """Delete a dataset and its rows."""
    try:
        ingest.delete_dataset(dataset_id)
    except ingest.IngestError as exc:
        raise HTTPException(404, str(exc)) from exc
    return DeleteResult(deleted=True, id=dataset_id)


@router.get("/{dataset_id}/preview", response_model=Preview)
def preview_dataset(dataset_id: str, limit: int = 25) -> Preview:
    """Return the first rows of a dataset for a quick sanity check."""
    try:
        return ingest.preview_dataset(dataset_id, limit=max(1, min(limit, 200)))
    except ingest.IngestError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/{dataset_id}/filters", response_model=FilterOptions)
def dataset_filters(dataset_id: str) -> FilterOptions:
    """Return the filter option lists for a dataset."""
    try:
        return ingest.filter_options(dataset_id)
    except ingest.IngestError as exc:
        raise HTTPException(404, str(exc)) from exc
