"""COT positioning logic, extracted from the monolith's app/services/cot_service.py.

Function names kept from the monolith: calculate_cot_score, calculate_gold_cot_score,
download_cftc_zip, read_cftc_file_from_zip, fetch_cot_data. What changed and why is in the README
(mapping table). Highlights: Supabase writes became SQLAlchemy, pandas became the stdlib csv module,
USD matches its contract by exact name, and publishing the event is a separate step (event_service).
"""

import asyncio
import csv
import io
import logging
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.cot_data import COTDataRecord

logger = logging.getLogger(__name__)

# CME Legacy Futures: EUR, GBP, JPY, CHF, CAD, AUD, NZD
CME_CONTRACT_NAMES = {
    "EUR": "EURO FX - CHICAGO MERCANTILE EXCHANGE",
    "GBP": "BRITISH POUND - CHICAGO MERCANTILE EXCHANGE",
    "JPY": "JAPANESE YEN - CHICAGO MERCANTILE EXCHANGE",
    "CHF": "SWISS FRANC - CHICAGO MERCANTILE EXCHANGE",
    "CAD": "CANADIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE",
    "AUD": "AUSTRALIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE",
    "NZD": "NZ DOLLAR - CHICAGO MERCANTILE EXCHANGE",
}
# USD Dollar Index: Traders in Financial Futures report (ICE Futures U.S.)
USD_CONTRACT_NAME = "USD INDEX - ICE FUTURES U.S."
GOLD_CONTRACT_NAME = "GOLD - COMMODITY EXCHANGE INC."

CFTC_LEGACY_URL = "https://www.cftc.gov/files/dea/history/deacot{year}.zip"
CFTC_TFF_URL = "https://www.cftc.gov/files/dea/history/fut_fin_txt_{year}.zip"
ALLOWED_HOST_SUFFIX = "cftc.gov"


class CftcError(Exception):
    pass


# --------------------------------------------------------------------------- scoring
def calculate_cot_score(net_position: int, max_contracts: int = 200000) -> dict:
    """Score COT positioning on a 0-100 scale."""
    normalized = (net_position / max_contracts) * 50 + 50
    cot_score = max(0, min(100, normalized))

    if cot_score >= 75:
        sentiment = "strongly_bullish"
    elif cot_score >= 60:
        sentiment = "bullish"
    elif cot_score >= 40:
        sentiment = "neutral"
    elif cot_score >= 25:
        sentiment = "bearish"
    else:
        sentiment = "strongly_bearish"

    return {"cot_score": round(cot_score, 2), "sentiment": sentiment}


def calculate_gold_cot_score(net_position: int) -> dict:
    """Same bands as currency scoring, calibrated to gold's position sizes.

    Reusing the currency constant (200000) would saturate gold's score: a normal reading of
    ~140k net long would already sit near the ceiling.
    """
    return calculate_cot_score(net_position, max_contracts=300000)


def score_for_asset(asset: str, net_position: int) -> dict:
    if asset == "XAU":
        return calculate_gold_cot_score(net_position)
    return calculate_cot_score(net_position)


# --------------------------------------------------------------------------- CFTC reports
@dataclass(frozen=True)
class ReportSpec:
    name: str
    url_template: str
    member_suffixes: tuple[str, ...]  # preferred file names inside the zip
    date_col: str
    name_col: str
    long_col: str
    short_col: str
    contracts: dict[str, str]  # asset -> EXACT contract name

    @property
    def required_columns(self) -> set[str]:
        return {self.date_col, self.name_col, self.long_col, self.short_col}


# CME legacy futures-only report: non-commercial positions (7 currencies + gold).
LEGACY_REPORT = ReportSpec(
    name="legacy",
    url_template=CFTC_LEGACY_URL,
    member_suffixes=("annual.txt",),
    date_col="As of Date in Form YYYY-MM-DD",
    name_col="Market and Exchange Names",
    long_col="Noncommercial Positions-Long (All)",
    short_col="Noncommercial Positions-Short (All)",
    contracts={**CME_CONTRACT_NAMES, "XAU": GOLD_CONTRACT_NAME},
)

# Traders in Financial Futures: leveraged-funds positions, used for the USD index only.
TFF_REPORT = ReportSpec(
    name="tff",
    url_template=CFTC_TFF_URL,
    member_suffixes=("FinFutYY.txt",),
    date_col="Report_Date_as_YYYY-MM-DD",
    name_col="Market_and_Exchange_Names",
    long_col="Lev_Money_Positions_Long_All",
    short_col="Lev_Money_Positions_Short_All",
    contracts={"USD": USD_CONTRACT_NAME},
)


@dataclass(frozen=True)
class Position:
    asset: str
    report_date: date
    long_contracts: int
    short_contracts: int

    @property
    def net(self) -> int:
        return self.long_contracts - self.short_contracts


@dataclass
class RawReport:
    dates: set[str] = field(default_factory=set)
    rows: dict[tuple[str, str], tuple[int, int]] = field(default_factory=dict)

    def merge(self, other: "RawReport") -> None:
        self.dates |= other.dates
        self.rows.update(other.rows)


@dataclass(frozen=True)
class Snapshot:
    latest_date: date
    previous_date: date | None
    latest: dict[str, Position]
    previous: dict[str, Position]


Downloader = Callable[[str], Awaitable[zipfile.ZipFile | None]]


async def download_cftc_zip(
    url: str,
    client: httpx.AsyncClient,
    *,
    max_bytes: int = 50 * 1024 * 1024,
    attempts: int = 3,
    retry_delay: float = 5.0,
) -> zipfile.ZipFile | None:
    """Download a CFTC yearly zip: host allowlist, size cap, 3 attempts. None when the file is a 404."""
    host = urlparse(url).hostname or ""
    if not (host == ALLOWED_HOST_SUFFIX or host.endswith("." + ALLOWED_HOST_SUFFIX)):
        raise CftcError(f"refusing to download from non-CFTC host: {host}")

    logger.info("Downloading CFTC COT file: %s", url)
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            async with client.stream("GET", url, follow_redirects=True) as response:
                if not (response.url.host or "").endswith(ALLOWED_HOST_SUFFIX):
                    raise CftcError(f"redirected to non-CFTC host: {response.url.host}")
                if response.status_code == 404:  # e.g. the new year's file is not published yet
                    return None
                response.raise_for_status()
                buffer = bytearray()
                async for chunk in response.aiter_bytes():
                    buffer.extend(chunk)
                    if len(buffer) > max_bytes:
                        raise CftcError("download exceeds the size limit")
            logger.info("CFTC COT download successful: %s bytes", len(buffer))
            try:
                return zipfile.ZipFile(io.BytesIO(bytes(buffer)))
            except zipfile.BadZipFile as exc:
                raise CftcError("download is not a valid zip") from exc
        except (httpx.HTTPError, CftcError) as exc:
            last_error = exc
            logger.warning("CFTC download attempt %s/%s failed: %s", attempt, attempts, exc)
            if attempt < attempts:
                await asyncio.sleep(retry_delay)
    raise CftcError(f"CFTC download failed after {attempts} attempts: {last_error}")


def make_downloader(client: httpx.AsyncClient, *, max_bytes: int, retry_delay: float) -> Downloader:
    async def downloader(url: str) -> zipfile.ZipFile | None:
        return await download_cftc_zip(url, client, max_bytes=max_bytes, retry_delay=retry_delay)

    return downloader


def _to_int(value: str) -> int:
    return int(value.strip().replace(",", ""))


def read_cftc_file_from_zip(z: zipfile.ZipFile, spec: ReportSpec, max_uncompressed: int) -> RawReport:
    """Stream the report CSV and keep only the contracts we track (the monolith loaded all of it)."""
    member = next(
        (
            info
            for preferred in spec.member_suffixes
            for info in z.infolist()
            if info.filename.lower().endswith(preferred.lower())
        ),
        None,
    )
    if member is None:
        raise CftcError(f"{spec.name}: could not find expected CFTC file. ZIP contains: {z.namelist()}")
    if member.file_size > max_uncompressed:
        raise CftcError(f"{spec.name}: {member.filename} exceeds the uncompressed size limit")

    by_name = {name: asset for asset, name in spec.contracts.items()}
    raw = RawReport()
    with z.open(member) as handle:
        text = io.TextIOWrapper(handle, encoding="utf-8", errors="replace", newline="")
        reader = csv.DictReader(text)
        missing = spec.required_columns - set(reader.fieldnames or [])
        if missing:  # schema drift must fail loudly, not write garbage
            raise CftcError(f"{spec.name}: columns missing from CFTC file: {sorted(missing)}")
        for row in reader:
            iso = row[spec.date_col].strip()[:10]
            raw.dates.add(iso)
            asset = by_name.get(row[spec.name_col].strip())  # exact match, never substring
            if asset:
                raw.rows[(iso, asset)] = (_to_int(row[spec.long_col]), _to_int(row[spec.short_col]))
    return raw


def build_snapshot(raw: RawReport) -> Snapshot:
    dates = sorted({date.fromisoformat(d) for d in raw.dates})
    if not dates:
        raise CftcError("CFTC file contained no report dates")
    latest, previous = dates[-1], (dates[-2] if len(dates) > 1 else None)

    def positions(day: date | None) -> dict[str, Position]:
        if day is None:
            return {}
        return {
            asset: Position(asset, day, long_, short_)
            for (iso, asset), (long_, short_) in raw.rows.items()
            if iso == day.isoformat()
        }

    return Snapshot(latest, previous, positions(latest), positions(previous))


async def load_snapshot(
    downloader: Downloader, spec: ReportSpec, year: int, max_uncompressed: int, url_template: str | None = None
) -> Snapshot:
    template = url_template or spec.url_template
    raw = RawReport()
    current = await downloader(template.format(year=year))
    if current:
        raw.merge(await asyncio.to_thread(read_cftc_file_from_zip, current, spec, max_uncompressed))
    if len(raw.dates) < 2:  # first report(s) of a new year: last week lives in last year's file
        older = await downloader(template.format(year=year - 1))
        if older:
            raw.merge(await asyncio.to_thread(read_cftc_file_from_zip, older, spec, max_uncompressed))
    if not raw.dates:
        raise CftcError(f"{spec.name}: no data available for {year}")
    return build_snapshot(raw)


# --------------------------------------------------------------------------- persistence
@dataclass
class IngestResult:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    published: int = 0
    errors: list[str] = field(default_factory=list)


async def _store(
    session: AsyncSession, pos: Position, prev: Position | None, now: datetime, result: IngestResult
) -> None:
    existing = (
        await session.execute(
            select(COTDataRecord).where(
                COTDataRecord.currency == pos.asset, COTDataRecord.report_date == pos.report_date
            )
        )
    ).scalar_one_or_none()
    net_change = pos.net - prev.net if prev else 0

    if existing is None:
        session.add(
            COTDataRecord(
                currency=pos.asset,
                report_date=pos.report_date,
                long_contracts=pos.long_contracts,
                short_contracts=pos.short_contracts,
                net_position=pos.net,
                net_change=net_change,
                fetched_at=now,
                **score_for_asset(pos.asset, pos.net),
            )
        )
        result.inserted += 1
    elif (existing.long_contracts, existing.short_contracts) != (pos.long_contracts, pos.short_contracts):
        scores = score_for_asset(pos.asset, pos.net)
        existing.long_contracts, existing.short_contracts = pos.long_contracts, pos.short_contracts
        existing.net_position, existing.net_change = pos.net, net_change
        existing.cot_score, existing.sentiment = scores["cot_score"], scores["sentiment"]
        existing.fetched_at = now
        existing.published_at = None  # revised CFTC data must be announced again
        result.updated += 1
    else:
        existing.fetched_at = now  # "last checked" timestamp for the UI; no event
        result.unchanged += 1


async def fetch_cot_data(
    sessions: async_sessionmaker[AsyncSession],
    downloader: Downloader,
    *,
    max_uncompressed: int,
    legacy_url: str = CFTC_LEGACY_URL,
    tff_url: str = CFTC_TFF_URL,
    today: date | None = None,
) -> IngestResult:
    """Fetch COT data for the 8 currencies + gold and persist it. Idempotent."""
    today = today or datetime.now(UTC).date()
    result = IngestResult()
    logger.info("Fetching COT data...")

    plan = [(LEGACY_REPORT, legacy_url)]
    snapshots = [await load_snapshot(downloader, LEGACY_REPORT, today.year, max_uncompressed, legacy_url)]
    try:  # USD failing must not block the other currencies
        snapshots.append(await load_snapshot(downloader, TFF_REPORT, today.year, max_uncompressed, tff_url))
        plan.append((TFF_REPORT, tff_url))
    except Exception as exc:
        result.errors.append(f"tff: {exc}")
        logger.error("USD COT error: %s", exc)

    now = datetime.now(UTC)
    async with sessions() as session:
        for (spec, _), snap in zip(plan, snapshots, strict=True):
            for asset in sorted(set(spec.contracts) - set(snap.latest)):
                result.errors.append(f"{asset}: contract missing from latest {spec.name} report")
            for asset, pos in snap.latest.items():
                await _store(session, pos, snap.previous.get(asset), now, result)
        await session.commit()

    logger.info("COT data update complete", extra={"count": result.inserted + result.updated})
    return result
