from dataclasses import dataclass
from datetime import datetime, date
from typing import Protocol

@dataclass(frozen=True)
class Channel:
    id: str
    name: str
    url: str = ''
    logo: str = ''
    name_verified: bool = False

@dataclass(frozen=True)
class Programme:
    start: datetime
    title: str
    stop: datetime | None = None
    description: str = ''
    category: str = ''
    subtitle: str = ''
    episode: str = ''
    rating: str = ''
    image: str = ''

class Source(Protocol):
    def channels(self) -> list[Channel]: ...
    def schedule(self, channel: Channel, day: date) -> list[Programme]: ...
    def close(self) -> None: ...

class StopSource(RuntimeError):
    """Stop requests to this source for the current run."""


class TransientNetworkError(StopSource):
    """Transport timeout/read interruption; eligible for delayed collection recovery."""


class ChannelUnavailable(ValueError):
    """Skip remaining dates of this channel for this run, not the source."""


class ScheduleUnavailable(ValueError):
    """Skip only this channel/date; preserve cached data."""


class ScheduleNotPublished(ScheduleUnavailable):
    """The source explicitly reports no schedule for the requested day."""
