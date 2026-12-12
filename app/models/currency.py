"""API schemas (monolith: app/models/currency.py held COTData alongside every other domain's models)."""

from datetime import date, datetime

from pydantic import BaseModel


class COTData(BaseModel):
    model_config = {"from_attributes": True}
    currency: str
    cot_score: float
    sentiment: str
    net_position: int
    long_contracts: int
    short_contracts: int
    net_change: int
    report_date: date
    fetched_at: datetime


class COTPositioningResponse(BaseModel):
    positioning: list[COTData]
