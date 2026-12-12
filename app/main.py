import asyncio
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.routes import admin, currency
from app.core import database
from app.core.config import get_settings
from app.core.logging_config import configure_logging
from app.services.cot_service import make_downloader
from app.services.event_service import DaprPublisher, LogPublisher


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()  # raises on unsafe configuration: the pod refuses to start
    configure_logging(settings.log_level)
    database.init_engine(settings.database_url)
    cftc_client = httpx.AsyncClient(timeout=settings.cftc_timeout_seconds)
    dapr_client = httpx.AsyncClient(timeout=10)
    app.state.settings = settings
    app.state.sessions = database.get_sessionmaker()
    app.state.ingest_lock = asyncio.Lock()
    app.state.downloader = make_downloader(
        cftc_client,
        max_bytes=settings.cftc_max_download_bytes,
        retry_delay=settings.cftc_retry_delay_seconds,
    )
    app.state.publisher = (
        DaprPublisher(dapr_client, settings.dapr_host, settings.dapr_http_port, settings.pubsub_name)
        if settings.events_backend == "dapr"
        else LogPublisher()
    )
    yield
    await cftc_client.aclose()
    await dapr_client.aclose()
    await database.dispose_engine()


app = FastAPI(title="TradedByDesign COT Positioning Service", version="1.0.0", lifespan=lifespan)
app.include_router(currency.router, prefix="/api/v1")
app.include_router(admin.router, prefix="/api/v1")


@app.get("/health/live", include_in_schema=False)
async def live() -> dict:
    return {"status": "alive", "service": "cot"}


@app.get("/health/ready", include_in_schema=False)
async def ready():
    try:
        async with database.get_sessionmaker()() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse({"status": "database unavailable"}, status_code=503)
    return {"status": "ready", "service": "cot"}
