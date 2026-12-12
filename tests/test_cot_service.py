import io
import json
import zipfile
from datetime import date
from pathlib import Path

import pytest

from app.services.cot_service import (
    LEGACY_REPORT,
    TFF_REPORT,
    CftcError,
    RawReport,
    build_snapshot,
    calculate_cot_score,
    calculate_gold_cot_score,
    read_cftc_file_from_zip,
    score_for_asset,
)
from tests.conftest import CAD, EURO, GOLD, USD, legacy_zip, make_zip, tff_zip, zip_bytes

LIMIT = 10**9
FIXTURES = Path(__file__).parent / "fixtures"


def parse(content: bytes, spec):
    return read_cftc_file_from_zip(zipfile.ZipFile(io.BytesIO(content)), spec, LIMIT)


# --------------------------------------------------------------------------- scoring
def _monolith(net_position: int, max_contracts: int) -> dict:
    """Reference copy of the monolith's calculate_cot_score / calculate_gold_cot_score."""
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


@pytest.mark.parametrize("net", range(-400_000, 400_001, 12_345))
def test_currency_scoring_matches_monolith(net):
    assert calculate_cot_score(net) == _monolith(net, 200_000)
    assert score_for_asset("EUR", net) == _monolith(net, 200_000)


@pytest.mark.parametrize("net", range(-600_000, 600_001, 23_456))
def test_gold_scoring_matches_monolith(net):
    assert calculate_gold_cot_score(net) == _monolith(net, 300_000)
    assert score_for_asset("XAU", net) == _monolith(net, 300_000)


def test_clamped_and_banded():
    assert calculate_cot_score(10**9)["cot_score"] == 100
    assert calculate_cot_score(-(10**9)) == {"cot_score": 0, "sentiment": "strongly_bearish"}
    assert calculate_cot_score(0) == {"cot_score": 50, "sentiment": "neutral"}


# --------------------------------------------------------------------------- real CFTC data vs monolith
def test_real_cftc_sample_matches_pandas_monolith_golden():
    """Fixtures are trimmed REAL CFTC files; golden values come from the monolith's pandas code."""
    golden = json.loads((FIXTURES / "golden_monolith.json").read_text())
    legacy = zip_bytes("annual.txt", (FIXTURES / "annual_sample.txt").read_bytes())
    snap = build_snapshot(parse(legacy, LEGACY_REPORT))
    for asset, expected in golden["legacy"].items():
        pos = snap.latest[asset]
        assert pos.report_date.isoformat() == expected["date"]
        assert (pos.long_contracts, pos.short_contracts, pos.net) == (
            expected["long"],
            expected["short"],
            expected["net"],
        )
        assert pos.net - snap.previous[asset].net == expected["net_change"]


def test_real_usd_uses_the_usd_index_not_a_dollar_lookalike():
    """The monolith matched 'DOLLAR' as a substring and stored the Canadian dollar's positions as USD."""
    golden = json.loads((FIXTURES / "golden_monolith.json").read_text())
    tff = zip_bytes("FinFutYY.txt", (FIXTURES / "FinFutYY_sample.txt").read_bytes())
    snap = build_snapshot(parse(tff, TFF_REPORT))
    correct = golden["usd_correct_exact_match"]
    assert snap.latest["USD"].net == correct["net"]
    assert snap.latest["USD"].net - snap.previous["USD"].net == correct["net_change"]
    assert golden["usd_monolith_substring_match"]["matched"].startswith("CANADIAN DOLLAR")
    assert snap.latest["USD"].net != golden["usd_monolith_substring_match"]["net"]


# --------------------------------------------------------------------------- parsing edge cases
def test_legacy_latest_and_previous():
    content = legacy_zip(
        [
            [EURO, "2026-07-21", "100", "40"],
            [EURO, "2026-07-28", "150", "50"],
            [GOLD, "2026-07-28", "300", "100"],
            ["WHEAT-SRW - CHICAGO BOARD OF TRADE", "2026-07-28", "9", "9"],
        ]
    )
    snap = build_snapshot(parse(content, LEGACY_REPORT))
    assert snap.latest_date == date(2026, 7, 28) and snap.previous_date == date(2026, 7, 21)
    assert snap.latest["EUR"].net == 100 and snap.previous["EUR"].net == 60
    assert snap.latest["XAU"].net == 200
    assert "WHEAT" not in str(snap.latest)


def test_usd_exact_match_synthetic():
    content = tff_zip([[CAD, "2026-07-28", "9000", "1000"], [USD, "2026-07-28", "700", "200"]])
    snap = build_snapshot(parse(content, TFF_REPORT))
    assert snap.latest["USD"].net == 500 and set(snap.latest) == {"USD"}


def test_single_date_has_no_previous():
    snap = build_snapshot(parse(legacy_zip([[EURO, "2026-01-06", "10", "5"]]), LEGACY_REPORT))
    assert snap.previous_date is None and snap.previous == {}


def test_prior_year_merge_supplies_previous_week():
    raw = RawReport()
    raw.merge(parse(legacy_zip([[EURO, "2027-01-05", "10", "5"]]), LEGACY_REPORT))
    raw.merge(parse(legacy_zip([[EURO, "2026-12-29", "8", "5"]]), LEGACY_REPORT))
    snap = build_snapshot(raw)
    assert snap.previous_date == date(2026, 12, 29) and snap.previous["EUR"].net == 3


def test_schema_drift_fails_loudly():
    content = make_zip("annual.txt", ["Market and Exchange Names", "Something Else"], [["x", "y"]])
    with pytest.raises(CftcError, match="columns missing"):
        parse(content, LEGACY_REPORT)


def test_missing_member_size_limit_and_bad_zip():
    with pytest.raises(CftcError, match="could not find expected"):
        parse(make_zip("other.txt", ["a"], [["1"]]), LEGACY_REPORT)
    with pytest.raises(CftcError, match="size limit"):
        read_cftc_file_from_zip(
            zipfile.ZipFile(io.BytesIO(legacy_zip([[EURO, "2026-07-28", "1", "1"]]))), LEGACY_REPORT, 10
        )
