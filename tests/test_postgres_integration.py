"""Runs against a REAL PostgreSQL (migrations + asyncpg + window query). Opt-in:

    TEST_DATABASE_URL=postgresql://user:pass@localhost:5432/cot pytest tests/test_postgres_integration.py

CI runs it against a postgres:16 service container.
"""

import os
import subprocess
import sys
from datetime import date

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.routes import currency
from app.core.config import Settings, get_settings, normalize_database_url
from app.core.database import get_session
from app.scheduler.cot_job import run_cot_update
from tests.conftest import EURO, GOLD, USD, FakeDownloader, FakePublisher, legacy_url, legacy_zip, tff_url, tff_zip

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


def alembic(*args: str) -> None:
    env = {**os.environ, "DATABASE_URL": URL}
    subprocess.run([sys.executable, "-m", "alembic", *args], check=True, env=env)  # noqa: S603


@pytest.fixture
async def pg_sessions():
    alembic("downgrade", "base")
    alembic("upgrade", "head")
    engine = create_async_engine(normalize_database_url(URL))
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_end_to_end_on_postgres(pg_sessions):
    files = {
        legacy_url(2026): legacy_zip(
            [
                [EURO, "2026-07-21", "100", "40"],
                [EURO, "2026-07-28", "150", "50"],
                [GOLD, "2026-07-21", "250000", "100000"],
                [GOLD, "2026-07-28", "300000", "100000"],
            ]
        ),
        tff_url(2026): tff_zip([[USD, "2026-07-21", "600", "200"], [USD, "2026-07-28", "700", "200"]]),
    }
    settings = Settings(database_url=URL)
    publisher = FakePublisher()
    first = await run_cot_update(pg_sessions, FakeDownloader(files), publisher, settings, today=date(2026, 7, 31))
    second = await run_cot_update(pg_sessions, FakeDownloader(files), publisher, settings, today=date(2026, 7, 31))
    assert (first.inserted, first.published) == (3, 3)
    assert (second.inserted, second.unchanged, second.published) == (0, 3, 0)

    app = FastAPI()
    app.include_router(currency.router, prefix="/api/v1")

    async def _session():
        async with pg_sessions() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_settings] = lambda: Settings(database_url=URL, auth_enabled=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        body = (await client.get("/api/v1/currency/cot-positioning")).json()["positioning"]
    assert [(r["currency"], r["net_position"]) for r in body] == [("EUR", 100), ("USD", 500), ("XAU", 200000)]

    async with pg_sessions() as s:  # the unique constraint really exists
        count = (await s.execute(text("SELECT count(*) FROM cot_data WHERE currency='EUR'"))).scalar_one()
    assert count == 1
