"""A simulated meter, and the ways its data goes wrong on the way to us."""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from metervee import Reading

from .datasets import Dataset

WRAP_WH = 10_000_000
"""A register with four digits and three decimals: it shows 0000.000 to 9999.999 kWh."""


@dataclass(frozen=True)
class Raw:
    """What a register showed (in Wh) at a minute after the data set's start."""

    minute: int
    shown_wh: int


def true_cumulative_wh(dataset: Dataset) -> list[int]:
    """Energy used since the start, in whole Wh, at every minute boundary.

    The register counts whole watt-hours, as a real one does, so this is the truth the
    readings are derived from and the truth the results are scored against.
    """
    watt_minutes = 0
    cumulative = [0]
    for watts in dataset.watts:
        watt_minutes += watts
        cumulative.append(watt_minutes // 60)
    return cumulative


def read_register(
    cumulative_wh: Sequence[int],
    *,
    first: int,
    every: int,
    start_at_wh: int,
    resets: Sequence[int] = (),
) -> list[Raw]:
    """Read the register every `every` minutes, starting at minute `first`.

    The register starts at `start_at_wh`, wraps at WRAP_WH, and goes back to zero at each
    minute in `resets` (a device reset: the energy is still used, the count is lost).
    """
    resets = sorted(resets)
    raws = []
    for minute in range(first, len(cumulative_wh), every):
        past = [reset for reset in resets if reset <= minute]
        shown = cumulative_wh[minute] - cumulative_wh[past[-1]] if past else start_at_wh + cumulative_wh[minute]
        raws.append(Raw(minute, shown % WRAP_WH))
    return raws


def drop_gaps(raws: Sequence[Raw], rng: random.Random, share: float) -> list[Raw]:
    """Lose about `share` of the readings in runs: mostly short, some of hours, a few of days."""
    lost: set[int] = set()
    target = int(len(raws) * share)
    while len(lost) < target:
        kind = rng.random()
        length = rng.randint(1, 3) if kind < 0.5 else rng.randint(4, 24) if kind < 0.85 else rng.randint(96, 288)
        length = min(length, target - len(lost))  # the last run is cut short: exactly `share` is lost
        start = rng.randint(1, max(1, len(raws) - length - 2))
        run = [index for index in range(start, min(start + length, len(raws) - 1)) if index not in lost]
        lost.update(run[: target - len(lost)])
    return [raw for index, raw in enumerate(raws) if index not in lost]


def corrupt_values(raws: Sequence[Raw], rng: random.Random, share: float) -> list[Raw]:
    """Replace about `share` of the readings with a value that has nothing to do with the register."""
    damaged = list(raws)
    for index in rng.sample(range(1, len(raws) - 1), int(len(raws) * share)):
        damaged[index] = Raw(raws[index].minute, rng.randrange(WRAP_WH))
    return damaged


def as_readings(dataset: Dataset, raws: Sequence[Raw], meter: str = "m") -> list[Reading]:
    """The same data as metervee readings, in kWh."""
    readings = []
    for raw in raws:
        moment = dataset.start + timedelta(minutes=raw.minute)
        readings.append(Reading(meter, moment, Decimal(raw.shown_wh) / 1000, moment, "simulation"))
    return readings
