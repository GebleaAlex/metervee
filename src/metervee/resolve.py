"""From a set of readings to one trusted reading per moment."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from decimal import Decimal

from .model import Reading

Strength = tuple[int, datetime, int, bool, Decimal, str]


def source_ranks(source_priority: Sequence[str]) -> dict[str, int]:
    """A number for each source, larger for the ones listed earlier."""
    return {source: len(source_priority) - index for index, source in enumerate(source_priority)}


def strength(reading: Reading, rank: dict[str, int], source_first: bool = False) -> Strength:
    """What decides between two readings for the same moment. The larger one wins."""
    value = reading.value if reading.value is not None else Decimal(0)
    source = rank.get(reading.source, 0)
    return (source if source_first else 0, reading.recorded_at, source, reading.is_void, value, reading.source)


def resolve(
    readings: Iterable[Reading],
    *,
    as_of: datetime | None = None,
    source_priority: Sequence[str] = (),
    source_first: bool = False,
) -> tuple[Reading, ...]:
    """Pick the reading that stands for each measured moment, sorted by time.

    When several readings claim the same meter and moment, the winner is the one recorded
    last; if they were recorded together, the one from the source listed first in
    `source_priority`; then a void beats a value, and a larger value beats a smaller one.
    Every tie is broken by the readings themselves, never by the order they arrived in,
    so the result depends only on which readings are in the set.

    With `source_first`, the source decides before the recording time does: a reading from
    a source listed earlier in `source_priority` stands, however late another one arrives.
    Sources that are not listed rank below all that are.

    `as_of` leaves out everything recorded after that moment. Voided moments are dropped.
    """
    rank = source_ranks(source_priority)
    winners: dict[tuple[str, datetime], Reading] = {}
    for reading in readings:
        if as_of is not None and reading.recorded_at > as_of:
            continue
        key = (reading.meter, reading.measured_at)
        current = winners.get(key)
        if current is None or strength(reading, rank, source_first) > strength(current, rank, source_first):
            winners[key] = reading

    kept = [reading for reading in winners.values() if not reading.is_void]
    kept.sort(key=lambda reading: (reading.meter, reading.measured_at))
    return tuple(kept)
