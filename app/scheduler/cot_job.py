"""COT update job (monolith: scheduler_service.run_cot_update ran ingestion AND rebuilt every score).

Here it ingests and announces. Rescoring is the scoring-service's job, triggered by the event.
Runs as a Kubernetes CronJob (`python -m app.scheduler.cot_job`), never inside API replicas.
"""

import asyncio
import logging
import sys
from datetime import date

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import database
from app.core.config import Settings, get_settings
from app.core.logging_config import configure_logging
from app.services.cot_service import Downloader, IngestResult, fetch_cot_data, make_downloader
from app.services.event_service import (
    DaprPublisher,
    LogPublisher,
    Publisher,
    publish_pending_cot_events,
    shutdown_sidecars,
    wait_for_dapr,
)

logger = logging.getLogger("cot-job")


async def run_cot_update(
    sessions: async_sessionmaker[AsyncSession],
    downloader: Downloader,
    publisher: Publisher,
    settings: Settings,
    today: date | None = None,
) -> IngestResult:
    result = await fetch_cot_data(
        sessions,
        downloader,
        max_uncompressed=settings.cftc_max_uncompressed_bytes,
        legacy_url=settings.cftc_legacy_url,
        tff_url=settings.cftc_tff_url,
        today=today,
    )
    await publish_pending_cot_events(sessions, publisher, settings.topic_cot_positioning_updated, result, today=today)
    return result


async def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    database.init_engine(settings.database_url)
    use_dapr = settings.events_backend == "dapr"
    exit_code = 1
    async with (
        httpx.AsyncClient(timeout=settings.cftc_timeout_seconds) as cftc_client,
        httpx.AsyncClient(timeout=10) as sidecar_client,
    ):
        try:
            publisher: Publisher = LogPublisher()
            if use_dapr:
                await wait_for_dapr(sidecar_client, settings.dapr_host, settings.dapr_http_port)
                publisher = DaprPublisher(
                    sidecar_client, settings.dapr_host, settings.dapr_http_port, settings.pubsub_name
                )
            downloader = make_downloader(
                cftc_client,
                max_bytes=settings.cftc_max_download_bytes,
                retry_delay=settings.cftc_retry_delay_seconds,
            )
            result = await run_cot_update(database.get_sessionmaker(), downloader, publisher, settings)
            logger.info("result: %s", result)
            for error in result.errors:
                logger.error(error)
            exit_code = 1 if result.errors else 0
        except Exception:
            logger.exception("COT update failed")
        finally:
            await database.dispose_engine()
            if use_dapr:  # otherwise the Job pod never completes
                await shutdown_sidecars(sidecar_client, settings.dapr_host, settings.dapr_http_port)
    return exit_code


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
