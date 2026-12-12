"""COT admin trigger (extracted from the monolith's api/routes/admin.py)."""

import asyncio
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request

from app.core.auth import require_admin

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin", tags=["Admin"])


async def _run_update(app) -> None:
    from app.scheduler.cot_job import run_cot_update  # local import avoids a circular import at startup

    async with app.state.ingest_lock:
        try:
            result = await run_cot_update(
                app.state.sessions, app.state.downloader, app.state.publisher, app.state.settings
            )
            logger.info("manual COT update finished: %s", result)
        except Exception:
            logger.exception("manual COT update failed")


@router.post("/update-cot", status_code=202)
async def trigger_cot_update(request: Request, background: BackgroundTasks, _admin=Depends(require_admin)) -> dict:
    """Replaces the monolith's x-admin-key endpoint: admin JWT now. Returns 202 (the monolith blocked
    until every score was rebuilt; rebuilding is the scoring-service's job now). Safe to repeat."""
    lock: asyncio.Lock = request.app.state.ingest_lock
    if lock.locked():
        raise HTTPException(status_code=409, detail="A COT update is already running")
    background.add_task(_run_update, request.app)
    return {"success": True, "message": "COT update accepted. Scoring is updated by cot.positioning.updated."}
