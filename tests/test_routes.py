from datetime import UTC, date, datetime

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI

from app.api.routes import currency
from app.core.auth import decode_token
from app.core.config import Settings, get_settings
from app.core.database import get_session
from app.models.cot_data import COTDataRecord


def add(s, currency_code, day, net=100, score=55.0):
    s.add(
        COTDataRecord(
            currency=currency_code,
            report_date=day,
            long_contracts=net + 10,
            short_contracts=10,
            net_position=net,
            net_change=5,
            cot_score=score,
            sentiment="neutral",
            fetched_at=datetime.now(UTC),
        )
    )


@pytest.fixture
async def client(sessions):
    app = FastAPI()
    app.include_router(currency.router, prefix="/api/v1")

    async def _session():
        async with sessions() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_settings] = lambda: Settings(
        database_url="sqlite+aiosqlite://", app_env="development", auth_enabled=False
    )
    async with sessions() as s:
        add(s, "EUR", date(2026, 7, 21), net=1)
        add(s, "EUR", date(2026, 7, 28), net=2)
        add(s, "XAU", date(2026, 7, 28), net=3)
        add(s, "ZZZ", date(2026, 7, 28), net=4)  # untracked
        await s.commit()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def test_cot_positioning_returns_latest_per_tracked_asset(client):
    body = (await client.get("/api/v1/currency/cot-positioning")).json()["positioning"]
    assert [(r["currency"], r["net_position"]) for r in body] == [("EUR", 2), ("XAU", 3)]
    assert set(body[0]) >= {"cot_score", "sentiment", "net_change", "report_date", "fetched_at"}


async def test_cot_scores_endpoint(client):
    assert (await client.get("/api/v1/currency/cot-scores/eur")).json()["net_position"] == 2
    assert (await client.get("/api/v1/currency/cot-scores/XAU")).status_code == 200  # monolith: always 400
    assert (await client.get("/api/v1/currency/cot-scores/GBP")).status_code == 404
    assert (await client.get("/api/v1/currency/cot-scores/ZZZ")).status_code == 400


SETTINGS = Settings(
    database_url="sqlite+aiosqlite://",
    app_env="staging",
    auth_enabled=True,
    oidc_issuer="https://kc/realms/tbd",
    oidc_jwks_url="https://kc/jwks",
)
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(**claims):
    base = {"sub": "u1", "iss": "https://kc/realms/tbd", "exp": 4_000_000_000}
    return jwt.encode({**base, **claims}, KEY, algorithm="RS256")


def test_token_claims_map_to_principal():
    p = decode_token(token(plan="pro", realm_access={"roles": ["admin"]}), KEY.public_key(), SETTINGS)
    assert (p.plan, p.is_admin) == ("pro", True)
    assert decode_token(token(), KEY.public_key(), SETTINGS).plan == "free"


def test_bad_tokens_rejected():
    for bad in (token(iss="https://evil/realms/tbd"), token(exp=1)):
        with pytest.raises(jwt.PyJWTError):
            decode_token(bad, KEY.public_key(), SETTINGS)


def test_unsafe_config_refuses_to_start():
    with pytest.raises(ValueError, match="AUTH_ENABLED"):
        Settings(database_url="x", app_env="production", auth_enabled=False)
    with pytest.raises(ValueError, match="OIDC"):
        Settings(database_url="x", app_env="staging", auth_enabled=True)
    url = Settings(database_url="postgresql://u:p@h/db", app_env="development").database_url
    assert url.startswith("postgresql+asyncpg://")
