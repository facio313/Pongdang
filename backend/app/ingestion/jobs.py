from collections.abc import Callable
from dataclasses import dataclass, replace

from app.ingestion.models import SourceBatch

COLLECTION_INTERVAL_SECONDS = 12 * 60 * 60

FORECAST_JOBS = frozenset(
    {
        "kma_ultra_forecast",
        "kma_short_forecast",
        "kma_mid_forecast",
        "kma_uv_forecast",
        "khoa_beach",
        "khoa_surfing",
        "khoa_mudflat",
        "khoa_tide_extrema",
        "khoa_tide_timeseries",
        "khoa_current_timeseries",
        "khoa_roms",
    }
)


@dataclass(frozen=True)
class Job:
    name: str
    interval_seconds: int
    fetch: Callable[[], SourceBatch] | None = None
    enabled: bool = True
    process: Callable[[], dict] | None = None
    disabled_reason: str = "KEY_NOT_CONFIGURED"
    external_collection: bool = False
    provider_interval_seconds: int | None = None

    @property
    def collects_external(self) -> bool:
        return self.external_collection or self.fetch is not None


def external_job(job: Job) -> Job:
    """Register a provider without losing its original failure retry policy."""
    return replace(
        job,
        external_collection=True,
        interval_seconds=max(COLLECTION_INTERVAL_SECONDS, job.interval_seconds),
        provider_interval_seconds=job.interval_seconds,
    )


def scheduled_interval(job: Job) -> int:
    """Keep longer provider schedules and independent internal timers."""
    if job.collects_external:
        return max(COLLECTION_INTERVAL_SECONDS, job.interval_seconds)
    return job.interval_seconds


def failure_backoff(job: Job, failures: int) -> int:
    """A manual refresh respects provider backoff, independent of the SSD limit."""
    interval = job.provider_interval_seconds or job.interval_seconds
    if job.collects_external:
        if job.name in FORECAST_JOBS:
            interval = min(1800, interval)
        interval = max(600, interval)
    return min(86400, interval * 2 ** min(failures, 6))
