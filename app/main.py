"""FastAPI application: JSON API under /api, static dashboard at /."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import APP_VERSION, WEB_DIR
from .db import get_conn, init_db
from .models import Health
from .routers import analytics, datasets, export

@asynccontextmanager
async def lifespan(_: FastAPI):
    """Make sure the database schema exists before the first request."""
    init_db()
    yield


app = FastAPI(
    title="Thiranex Sales & Revenue Analysis Dashboard",
    version=APP_VERSION,
    description="Import sales data and explore revenue KPIs, trends and product performance.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health", response_model=Health, tags=["meta"])
def health() -> Health:
    """Liveness probe with a quick dataset count."""
    try:
        with get_conn() as conn:
            count = conn.execute("SELECT COUNT(*) AS n FROM datasets").fetchone()["n"]
    except Exception:
        count = 0
    return Health(status="ok", version=APP_VERSION, datasets=int(count))


app.include_router(datasets.router, prefix="/api")
app.include_router(analytics.router, prefix="/api")
app.include_router(export.router, prefix="/api")


@app.get("/api", include_in_schema=False)
def api_index() -> JSONResponse:
    """Point humans at the generated docs."""
    return JSONResponse({"docs": "/docs", "health": "/api/health"})


if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
else:  # pragma: no cover - only during a fresh checkout
    @app.get("/")
    def missing_frontend() -> FileResponse:
        return FileResponse(Path(__file__).parent / "README-missing-web.txt")
