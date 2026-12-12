import csv
import io
import zipfile

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.cot_data import Base
from app.services.cot_service import CFTC_LEGACY_URL, CFTC_TFF_URL


@pytest.fixture
async def sessions():
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def make_zip(member: str, header: list[str], rows: list[list[str]]) -> bytes:
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(header)
    writer.writerows(rows)
    return zip_bytes(member, text.getvalue().encode())


def zip_bytes(member: str, content: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(member, content)
    return buffer.getvalue()


LEGACY_HEADER = [
    "Market and Exchange Names",
    "As of Date in Form YYYY-MM-DD",
    "Noncommercial Positions-Long (All)",
    "Noncommercial Positions-Short (All)",
]
TFF_HEADER = [
    "Market_and_Exchange_Names",
    "Report_Date_as_YYYY-MM-DD",
    "Lev_Money_Positions_Long_All",
    "Lev_Money_Positions_Short_All",
]
EURO = "EURO FX - CHICAGO MERCANTILE EXCHANGE"
GOLD = "GOLD - COMMODITY EXCHANGE INC."
CAD = "CANADIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE"
USD = "USD INDEX - ICE FUTURES U.S."


def legacy_zip(rows):
    return make_zip("annual.txt", LEGACY_HEADER, rows)


def tff_zip(rows):
    return make_zip("FinFutYY.txt", TFF_HEADER, rows)


def legacy_url(year):
    return CFTC_LEGACY_URL.format(year=year)


def tff_url(year):
    return CFTC_TFF_URL.format(year=year)


class FakeDownloader:
    """url -> zip bytes. Unknown URLs behave like a CFTC 404 (None)."""

    def __init__(self, files):
        self.files = files
        self.calls = []

    async def __call__(self, url):
        self.calls.append(url)
        content = self.files.get(url)
        return zipfile.ZipFile(io.BytesIO(content)) if content else None


class FakePublisher:
    def __init__(self, fail=False):
        self.fail = fail
        self.sent = []

    async def publish(self, topic, key, payload):
        if self.fail:
            raise RuntimeError("broker down")
        self.sent.append((topic, key, payload))
