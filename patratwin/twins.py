"""Projections of validated sensor events. Never infer missing physical state."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .sources import Batch
from .telemetry import PROBE, VISIT

PLANTS = tuple(f"P{k}" for k in range(1, 10))
IST = timezone(timedelta(hours=5, minutes=30))
PROBE_LIMIT = timedelta(minutes=2)
VISIT_LIMIT = timedelta(minutes=10)


def captured(event: dict) -> datetime:
    return datetime.fromisoformat(event["captured_utc"])


@dataclass(frozen=True)
class Twin:
    plant: str
    now: datetime
    probes: tuple[dict, ...]
    visits: tuple[dict, ...]

    @property
    def channel(self):
        return "CH0" + self.plant[1]

    @property
    def valve(self):
        return "V0" + self.plant[1]

    @property
    def status(self):
        if not self.probes:
            return "Awaiting data"
        latest = self.probes[0]
        if latest["quality"] != "ok":
            return "Invalid probe"
        if self.now - captured(latest) > PROBE_LIMIT:
            return "Stale probe"
        return "Fresh probe"

    @property
    def visit_status(self):
        if not self.visits:
            return "No visit"
        if self.visits[0]["view_status"] == "missed":
            return "Missed view"
        if self.now - captured(self.visits[0]) > VISIT_LIMIT:
            return "Stale visit"
        return "Fresh visit"

    @property
    def moisture(self):
        return self.probes[0]["moisture"] if self.status == "Fresh probe" else None


def project(batch: Batch, now: datetime) -> list[Twin]:
    if now.utcoffset() is None:
        raise ValueError("Clock must be timezone-aware")

    def series(plant: str, topic: str):
        return tuple(
            sorted(
                (
                    event
                    for event in batch.events
                    if event["plant_id"] == plant
                    and event["topic"] == topic
                    and captured(event) <= now
                ),
                key=captured,
                reverse=True,
            )
        )

    return [Twin(plant, now, series(plant, PROBE), series(plant, VISIT)) for plant in PLANTS]
