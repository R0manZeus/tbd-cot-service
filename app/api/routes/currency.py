"""COT endpoints (extracted from the monolith's api/routes/currency.py; paths are unchanged,
so the frontend contract and Istio routing rules stay simple)."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_current_user, require_not_free
from app.core.database import get_session
from app.models.cot_data import COTDataRecord
from app.models.currency import COTData, COTPositioningResponse

router = APIRouter(prefix="/currency", tags=["Currency"], dependencies=[Depends(get_current_user)])

MAJOR_CURRENCIES = ["USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"]


@router.get("/cot-positioning", response_model=COTPositioningResponse)
async def get_cot_positioning(
    session: AsyncSession = Depends(get_session), _plan=Depends(require_not_free)
) -> COTPositioningResponse:
    """Latest report per tracked asset (majors + XAU), computed in SQL.

    The monolith fetched the whole table ordered by date and kept the first row per currency in Python.
    """
    all_currencies = MAJOR_CURRENCIES + ["XAU"]
    ranked = (
        select(
            COTDataRecord.id.label("id"),
            func.row_number()
            .over(partition_by=COTDataRecord.currency, order_by=COTDataRecord.report_date.desc())
            .label("rn"),
        )
        .where(COTDataRecord.currency.in_(all_currencies))
        .subquery()
    )
    rows = (
        (
            await session.execute(
                select(COTDataRecord)
                .join(ranked, COTDataRecord.id == ranked.c.id)
                .where(ranked.c.rn == 1)
                .order_by(COTDataRecord.currency)
            )
        )
        .scalars()
        .all()
    )
    return COTPositioningResponse(positioning=[COTData.model_validate(r) for r in rows])


@router.get("/cot-scores/{currency}", response_model=COTData)
async def get_cot_score(
    currency: str, session: AsyncSession = Depends(get_session), _plan=Depends(require_not_free)
) -> COTData:
    """COT data with fetch timestamp for one currency (XAU is accepted; the monolith always 400'd it)."""
    currency = currency.upper()
    allowed = MAJOR_CURRENCIES + ["XAU"]
    if currency not in allowed:
        raise HTTPException(status_code=400, detail=f"Currency must be one of {allowed}")
    row = (
        await session.execute(
            select(COTDataRecord)
            .where(COTDataRecord.currency == currency)
            .order_by(COTDataRecord.report_date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail=f"No COT data found for {currency}")
    return COTData.model_validate(row)
