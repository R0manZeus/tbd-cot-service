"""Regenerates tests/fixtures/*: trimmed REAL CFTC samples + the monolith's (pandas) results as golden values.

Dev-only (needs pandas, which is deliberately not a runtime dependency):
    python scripts/generate_golden.py path/to/annual.txt path/to/FinFutYY.txt
The pandas block below is the monolith's cot_service.fetch_cot_data logic, unchanged.
"""

import csv
import json
import sys
from pathlib import Path

import pandas as pd

LEGACY = {
    "EUR": "EURO FX - CHICAGO MERCANTILE EXCHANGE",
    "GBP": "BRITISH POUND - CHICAGO MERCANTILE EXCHANGE",
    "JPY": "JAPANESE YEAN - CHICAGO MERCANTILE EXCHANGE".replace("YEAN", "YEN"),
    "CHF": "SWISS FRANC - CHICAGO MERCANTILE EXCHANGE",
    "CAD": "CANADIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE",
    "AUD": "AUSTRALIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE",
    "NZD": "NZ DOLLAR - CHICAGO MERCANTILE EXCHANGE",
    "XAU": "GOLD - COMMODITY EXCHANGE INC.",
}
USD = "USD INDEX - ICE FUTURES U.S."
out = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
legacy_path, tff_path = sys.argv[1], sys.argv[2]


def monolith_net(df, date_col, name_col, long_col, short_col, name, exact=True):
    dates = sorted(df[date_col].unique())
    latest, prev = dates[-1], (dates[-2] if len(dates) >= 2 else dates[-1])
    cur = df[df[date_col] == latest]
    row = cur[cur[name_col] == name] if exact else cur[cur[name_col].str.contains("DOLLAR", case=False, na=False)]
    if row.empty:
        return None
    row = row.iloc[0]
    net = int(row[long_col]) - int(row[short_col])
    p = df[(df[date_col] == prev) & (df[name_col] == name)]
    change = net - (int(p.iloc[0][long_col]) - int(p.iloc[0][short_col])) if not p.empty else 0
    return {
        "date": str(latest)[:10],
        "long": int(row[long_col]),
        "short": int(row[short_col]),
        "net": net,
        "net_change": change,
        "matched": row[name_col],
    }


leg = pd.read_csv(legacy_path, low_memory=False)
fin = pd.read_csv(tff_path, low_memory=False)
L = (
    "As of Date in Form YYYY-MM-DD",
    "Market and Exchange Names",
    "Noncommercial Positions-Long (All)",
    "Noncommercial Positions-Short (All)",
)
F = (
    "Report_Date_as_YYYY-MM-DD",
    "Market_and_Exchange_Names",
    "Lev_Money_Positions_Long_All",
    "Lev_Money_Positions_Short_All",
)
golden = {
    "legacy": {a: monolith_net(leg, *L, n) for a, n in LEGACY.items()},
    "usd_correct_exact_match": monolith_net(fin, *F, USD),
    "usd_monolith_substring_match": monolith_net(fin, *F, USD, exact=False),
}
(out / "golden_monolith.json").write_text(json.dumps(golden, indent=2))


def trim(src, dest, date_col, name_col, names, keep_dates=3):
    with open(src, newline="", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        header = reader.fieldnames
    dates = sorted({r[date_col] for r in rows})[-keep_dates:]
    kept = [r for r in rows if r[date_col] in dates and r[name_col].strip() in names]
    with open(dest, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header)
        w.writeheader()
        w.writerows(kept)
    return len(kept)


decoys = {"WHEAT-SRW - CHICAGO BOARD OF TRADE", "AUSTRALIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE"}
print("legacy rows", trim(legacy_path, out / "annual_sample.txt", L[0], L[1], set(LEGACY.values()) | decoys))
print(
    "tff rows",
    trim(
        tff_path,
        out / "FinFutYY_sample.txt",
        F[0],
        F[1],
        {
            USD,
            "CANADIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE",
            "NZ DOLLAR - CHICAGO MERCANTILE EXCHANGE",
            "AUSTRALIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE",
            "EURO FX - CHICAGO MERCANTILE EXCHANGE",
        },
    ),
)
