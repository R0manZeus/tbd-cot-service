import asyncio
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.api.routes import admin
from app.core.auth import Principal, get_current_user
from app.core.config import Settings
from app.models.cot_data import COTDataRecord
from tests.conftest import EURO, USD, FakeDownloader, FakePublisher, legacy_url, legacy_zip, tff_url, tff_zip


def make_app(sessions, principal: Principal) -> FastAPI:
    today = datetime.now(UTC).date()
    previous, latest = (today - timedelta(days=10)).isoformat(), (today - timedelta(days=3)).isoformat()
    app = FastAPI()
    app.include_router(admin.router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: principal
    app.state.settings = Settings(database_url="sqlite+aiosqlite://")
    app.state.sessions = sessions
    app.state.ingest_lock = asyncio.Lock()
    app.state.publisher = FakePublisher()
    app.state.downloader = FakeDownloader(
        {
            legacy_url(today.year): legacy_zip([[EURO, previous, "100", "40"], [EURO, latest, "150", "50"]]),
            tff_url(today.year): tff_zip([[USD, previous, "600", "200"], [USD, latest, "700", "200"]]),
        }
    )
    return app


async def test_admin_triggers_update_and_gets_202(sessions):
    app = make_app(sessions, Principal("a", "pro", frozenset({"admin"})))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        response = await client.post("/api/v1/admin/update-cot")
    assert response.status_code == 202
    async with sessions() as s:
        stored = {r.currency for r in (await s.execute(select(COTDataRecord))).scalars()}
    assert {"EUR", "USD"} <= stored
    assert {key for _, key, _ in app.state.publisher.sent} >= {"EUR", "USD"}


async def test_non_admin_is_forbidden_even_on_paid_plan(sessions):
    app = make_app(sessions, Principal("u", "pro", frozenset()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        assert (await client.post("/api/v1/admin/update-cot")).status_code == 403
    assert app.state.publisher.sent == []


async def test_concurrent_trigger_is_rejected(sessions):
    app = make_app(sessions, Principal("a", "pro", frozenset({"admin"})))
    async with app.state.ingest_lock:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
            assert (await client.post("/api/v1/admin/update-cot")).status_code == 409
