"""The time grid that consumption is reported on."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

_DAY = timedelta(days=1)
_UNITS = {"s": timedelta(seconds=1), "min": timedelta(minutes=1), "h": timedelta(hours=1), "d": _DAY}


@dataclass(frozen=True, slots=True)
class Grid:
    """Equal cells of `step`, restarting at every local midnight in `tz`.

    Cells are measured in elapsed time, not wall-clock time. So on the day clocks go
    forward the local day has 23 hours and 92 quarter-hours, on the day they go back it
    has 25 and 100, and a daily cell is that whole 23 or 25 hour day.
    """

    step: timedelta
    tz: str = "UTC"

    def __post_init__(self) -> None:
        if self.step <= timedelta(0) or self.step > _DAY or _DAY % self.step:
            raise ValueError("step must divide a day evenly (for example 15min, 1h or 1d)")
        ZoneInfo(self.tz)  # fails early on an unknown zone

    @classmethod
    def parse(cls, step: str, tz: str = "UTC") -> Grid:
        """Build a grid from a string such as "15min", "1h" or "1d"."""
        match = re.fullmatch(r"(\d+)\s*(s|min|h|d)", step.strip())
        if match is None:
            raise ValueError(f"cannot read step {step!r}; use a form like '15min', '1h' or '1d'")
        return cls(int(match[1]) * _UNITS[match[2]], tz)

    def cells(self, start: datetime, end: datetime) -> Iterator[tuple[datetime, datetime]]:
        """Yield (start, end) in UTC for every cell that begins in [start, end)."""
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("start and end must be timezone-aware")
        zone = ZoneInfo(self.tz)
        day = start.astimezone(zone).date()
        while True:
            day_start = _midnight(day, zone)
            if day_start >= end:
                return
            day += _DAY
            day_end = _midnight(day, zone)
            if day_end <= day_start:
                # The zone skipped this calendar day (Samoa, 30 December 2011): it has no cells.
                continue
            if self.step == _DAY:
                # A daily cell is the local day itself, however long the clock change makes it.
                if start <= day_start:
                    yield day_start, day_end
                continue
            cell_start = day_start
            while cell_start < day_end:
                # A day whose length is not a multiple of the step ends with a shorter cell.
                cell_end = min(cell_start + self.step, day_end)
                if start <= cell_start < end:
                    yield cell_start, cell_end
                cell_start = cell_end


def _midnight(day: date, zone: ZoneInfo) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=zone).astimezone(UTC)


def month_edges(start: datetime, end: datetime, tz: str = "UTC") -> list[datetime]:
    """The starts of the local calendar months from the one holding `start` to the one after `end`.

    Consecutive edges are the months to pass to `Engine.totals`. Months are not a `Grid`,
    because they are not equal cells.
    """
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("start and end must be timezone-aware")
    zone = ZoneInfo(tz)
    local = start.astimezone(zone)
    year, month = local.year, local.month
    edges = []
    while True:
        edge = _midnight(date(year, month, 1), zone)
        edges.append(edge)
        if edge >= end:
            return edges
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
