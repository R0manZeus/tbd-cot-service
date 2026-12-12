"""End to end: fetch_cot_data + event publishing (run_cot_update), real SQL, fake CFTC + broker."""

from datetime import date

from sqlalchemy import select

from app.core.config import Settings
from app.models.cot_data import COTDataRecord
from app.scheduler.cot_job import run_cot_update
from app.services.cot_service import score_for_asset
from tests.conftest import (
    EURO,
    GOLD,
    USD,
    FakeDownloader,
    FakePublisher,
    legacy_url,
    legacy_zip,
    tff_url,
    tff_zip,
)

TODAY = date(2026, 7, 31)
SETTINGS = Settings(database_url="sqlite+aiosqlite://")


def files(eur_long="150"):
    return {
        legacy_url(2026): legacy_zip(
            [
                [EURO, "2026-07-21", "100", "40"],
                [EURO, "2026-07-28", eur_long, "50"],
                [GOLD, "2026-07-21", "250000", "100000"],
                [GOLD, "2026-07-28", "300000", "100000"],
            ]
        ),
        tff_url(2026): tff_zip([[USD, "2026-07-21", "600", "200"], [USD, "2026-07-28", "700", "200"]]),
    }


async def update(sessions, downloader, publisher, today=TODAY):
    return await run_cot_update(sessions, downloader, publisher, SETTINGS, today=today)


async def rows(sessions):
    async with sessions() as s:
        return {r.currency: r for r in (await s.execute(select(COTDataRecord))).scalars()}


async def test_first_run_stores_scores_and_publishes(sessions):
    pub = FakePublisher()
    result = await update(sessions, FakeDownloader(files()), pub)
    stored = await rows(sessions)
    assert set(stored) == {"EUR", "XAU", "USD"}
    assert stored["EUR"].net_position == 100 and stored["EUR"].net_change == 40
    assert stored["XAU"].cot_score == 83.33  # 300k gold calibration; the FX constant would clamp to 100
    assert stored["USD"].net_position == 500 and stored["USD"].net_change == 100
    assert result.inserted == 3 and result.published == 3
    assert any("GBP" in e for e in result.errors)  # missing contracts are reported (job exits non-zero)
    assert {t for t, _, _ in pub.sent} == {"cot.positioning.updated"}
    assert {k for _, k, _ in pub.sent} == {"EUR", "XAU", "USD"}
    eur = next(p for _, k, p in pub.sent if k == "EUR")
    # nothing older is stored yet, so last week's score is derived from net_change (net 60)
    assert eur["previous_report_date"] is None
    assert eur["previous_cot_score"] == score_for_asset("EUR", 60)["cot_score"]


async def test_second_run_is_idempotent_and_publishes_nothing(sessions):
    downloader = FakeDownloader(files())
    await update(sessions, downloader, FakePublisher())
    first = (await rows(sessions))["EUR"].fetched_at
    pub = FakePublisher()
    result = await update(sessions, downloader, pub)
    assert (result.inserted, result.updated, result.unchanged, result.published) == (0, 0, 3, 0)
    assert pub.sent == []
    assert (await rows(sessions))["EUR"].fetched_at >= first  # "last checked" still advances


async def test_revised_data_is_republished(sessions):
    await update(sessions, FakeDownloader(files()), FakePublisher())
    pub = FakePublisher()
    result = await update(sessions, FakeDownloader(files(eur_long="175")), pub)
    assert result.updated == 1 and [k for _, k, _ in pub.sent] == ["EUR"]
    assert (await rows(sessions))["EUR"].net_position == 125


async def test_broker_outage_loses_no_events(sessions):
    downloader = FakeDownloader(files())
    down = await update(sessions, downloader, FakePublisher(fail=True))
    assert down.published == 0 and any("broker down" in e for e in down.errors)
    assert all(r.published_at is None for r in (await rows(sessions)).values())
    up = FakePublisher()
    recovered = await update(sessions, downloader, up)
    assert recovered.published == 3 and len(up.sent) == 3


async def test_event_links_to_previous_stored_report(sessions):
    await update(sessions, FakeDownloader(files()), FakePublisher())
    newer = {
        legacy_url(2026): legacy_zip([[EURO, "2026-07-28", "150", "50"], [EURO, "2026-08-04", "160", "50"]]),
        tff_url(2026): tff_zip([[USD, "2026-07-28", "700", "200"], [USD, "2026-08-04", "710", "200"]]),
    }
    pub = FakePublisher()
    await update(sessions, FakeDownloader(newer), pub, today=date(2026, 8, 5))
    eur = next(p for _, k, p in pub.sent if k == "EUR")
    assert eur["report_date"] == "2026-08-04" and eur["previous_report_date"] == "2026-07-28"
    assert eur["net_change"] == 10


async def test_new_year_borrows_previous_week_from_last_years_file(sessions):
    downloader = FakeDownloader(
        {
            legacy_url(2027): legacy_zip([[EURO, "2027-01-05", "110", "50"]]),
            legacy_url(2026): legacy_zip([[EURO, "2026-12-29", "100", "50"]]),
            tff_url(2027): tff_zip([[USD, "2027-01-05", "10", "5"]]),
            tff_url(2026): tff_zip([[USD, "2026-12-29", "8", "5"]]),
        }
    )
    await update(sessions, downloader, FakePublisher(), today=date(2027, 1, 8))
    stored = await rows(sessions)
    assert stored["EUR"].net_change == 10 and stored["USD"].net_change == 2


async def test_usd_failure_does_not_block_other_currencies(sessions):
    broken = files()
    del broken[tff_url(2026)]
    result = await update(sessions, FakeDownloader(broken), FakePublisher())
    assert set(await rows(sessions)) == {"EUR", "XAU"}
    assert any(e.startswith("tff:") for e in result.errors)
