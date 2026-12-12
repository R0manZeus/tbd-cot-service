"""Event contract + publishers (new in the microservice; see contracts/events/)."""

import asyncio
import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

import httpx
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.cot_data import COTDataRecord
from app.services.cot_service import IngestResult, score_for_asset

logger = logging.getLogger(__name__)
_NAMESPACE = uuid.UUID("6f1d5c1e-4a0b-4c53-9a43-0f6a1c1f7a11")
REPUBLISH_WINDOW_DAYS = 30


class COTPositioningUpdatedV1(BaseModel):
    schema_version: int = 1
    event_id: str  # deterministic: consumers dedupe on it
    currency: str
    report_date: date
    long_contracts: int
    short_contracts: int
    net_position: int
    net_change: int
    cot_score: float
    sentiment: str
    previous_report_date: date | None
    previous_cot_score: float | None
    fetched_at: datetime


def build_cot_positioning_updated(row: COTDataRecord, previous: COTDataRecord | None) -> COTPositioningUpdatedV1:
    if previous is not None:
        previous_date, previous_score = previous.report_date, previous.cot_score
    else:  # first rows after deployment: derive last week's score from the stored net change
        previous_date = None
        previous_score = score_for_asset(row.currency, row.net_position - row.net_change)["cot_score"]
    return COTPositioningUpdatedV1(
        event_id=str(
            uuid.uuid5(_NAMESPACE, f"cot.positioning.updated:{row.currency}:{row.report_date}:{row.net_position}")
        ),
        currency=row.currency,
        report_date=row.report_date,
        long_contracts=row.long_contracts,
        short_contracts=row.short_contracts,
        net_position=row.net_position,
        net_change=row.net_change,
        cot_score=row.cot_score,
        sentiment=row.sentiment,
        previous_report_date=previous_date,
        previous_cot_score=previous_score,
        fetched_at=row.fetched_at,
    )


class Publisher(Protocol):
    async def publish(self, topic: str, key: str, payload: dict) -> None: ...


class LogPublisher:
    """Local development: no broker, just log what would be published."""

    async def publish(self, topic: str, key: str, payload: dict) -> None:
        logger.info("event (log backend) topic=%s key=%s payload=%s", topic, key, payload)


class DaprPublisher:
    def __init__(
        self,
        client: httpx.AsyncClient,
        host: str,
        port: int,
        pubsub: str,
        attempts: int = 3,
        retry_delay: float = 1.0,
    ) -> None:
        self._client = client
        self._base = f"http://{host}:{port}/v1.0"
        self._pubsub = pubsub
        self._attempts = attempts
        self._retry_delay = retry_delay

    async def publish(self, topic: str, key: str, payload: dict) -> None:
        url = f"{self._base}/publish/{self._pubsub}/{topic}"
        last: Exception | None = None
        for attempt in range(1, self._attempts + 1):
            try:
                # partitionKey = currency keeps one currency's events ordered within a partition
                response = await self._client.post(url, json=payload, params={"metadata.partitionKey": key})
                response.raise_for_status()
                return
            except httpx.HTTPError as exc:
                last = exc
                if attempt < self._attempts:
                    await asyncio.sleep(self._retry_delay * attempt)
        raise RuntimeError(f"publish to {topic} failed: {last}")


async def wait_for_dapr(client: httpx.AsyncClient, host: str, port: int, timeout: float = 60) -> None:
    """Jobs start alongside the sidecar; wait until it can accept outbound calls."""
    deadline = asyncio.get_running_loop().time() + timeout
    base = f"http://{host}:{port}/v1.0"
    while True:
        for path in ("/healthz/outbound", "/healthz"):
            try:
                response = await client.get(base + path)
                if response.status_code in (200, 204):
                    return
                if response.status_code != 404:
                    break
            except httpx.HTTPError:
                break
        if asyncio.get_running_loop().time() > deadline:
            raise TimeoutError("Dapr sidecar did not become ready")
        await asyncio.sleep(1)


async def shutdown_sidecars(client: httpx.AsyncClient, host: str, port: int) -> None:
    """Sidecars keep Job pods alive forever; ask them to exit. Best effort."""
    for url in (f"http://{host}:{port}/v1.0/shutdown", "http://127.0.0.1:15020/quitquitquit"):
        try:
            await client.post(url, timeout=3)
        except httpx.HTTPError:
            pass


async def publish_pending_cot_events(
    sessions: async_sessionmaker[AsyncSession],
    publisher: Publisher,
    topic: str,
    result: IngestResult,
    today: date | None = None,
) -> None:
    """At-least-once delivery: rows stay `published_at IS NULL` until the broker accepted the event."""
    cutoff = (today or datetime.now(UTC).date()) - timedelta(days=REPUBLISH_WINDOW_DAYS)
    async with sessions() as session:
        pending = (
            (
                await session.execute(
                    select(COTDataRecord)
                    .where(COTDataRecord.published_at.is_(None), COTDataRecord.report_date >= cutoff)
                    .order_by(COTDataRecord.report_date, COTDataRecord.currency)
                )
            )
            .scalars()
            .all()
        )
        for row in pending:
            previous = (
                await session.execute(
                    select(COTDataRecord)
                    .where(COTDataRecord.currency == row.currency, COTDataRecord.report_date < row.report_date)
                    .order_by(COTDataRecord.report_date.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            event = build_cot_positioning_updated(row, previous)
            try:
                await publisher.publish(topic, row.currency, event.model_dump(mode="json"))
            except Exception as exc:  # stays unpublished; retried on the next run
                result.errors.append(f"publish {row.currency} {row.report_date}: {exc}")
                continue
            row.published_at = datetime.now(UTC)
            await session.commit()
            result.published += 1
            logger.info(
                "published cot.positioning.updated", extra={"currency": row.currency, "event_id": event.event_id}
            )
