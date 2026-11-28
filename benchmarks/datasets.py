"""Ground truth for the benchmark: how much a meter really used, minute by minute."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path


@dataclass(frozen=True)
class Dataset:
    """Real consumption of one meter.

    `watts[i]` is the average power in minute `i` after `start`, in whole watts. One
    watt for one minute is the unit everything else is built from, so the truth is made
    of integers and nothing is rounded on the way in.
    """

    name: str
    start: datetime
    watts: tuple[int, ...]

    @property
    def minutes(self) -> int:
        return len(self.watts)


def synthetic_household(seed: int = 1, days: int = 365) -> Dataset:
    """A made-up household: a fridge that cycles, a daily rhythm, and appliances that come on in bursts.

    It is deliberately bursty. A kettle is 2 kW for three minutes, so spreading an hour's
    consumption evenly is a poor guess, as it is with real households.
    """
    rng = random.Random(seed)
    minutes = days * 1440
    watts = [0] * minutes

    for minute in range(minutes):
        hour = (minute % 1440) / 60
        day = minute // 1440
        season = 1 + 0.35 * math.cos(2 * math.pi * (day - 15) / 365)  # more in winter
        standby = 60 + 25 * math.sin(2 * math.pi * hour / 24)
        fridge = 110 if (minute + seed * 7) % 55 < 18 else 0
        evening = 220 * math.exp(-((hour - 20) ** 2) / 6) + 90 * math.exp(-((hour - 7.5) ** 2) / 2)
        watts[minute] = int((standby + evening) * season + fridge + rng.uniform(-8, 8))

    def burst(start: int, length: int, power: int) -> None:
        for minute in range(start, min(start + length, minutes)):
            watts[minute] += power

    for day in range(days):
        base = day * 1440
        weekend = day % 7 >= 5
        for _ in range(rng.choice([2, 3, 4])):  # kettle
            burst(base + rng.choice([rng.randint(390, 520), rng.randint(960, 1320)]), 3, 2000)
        if rng.random() < 0.8:  # cooking
            burst(base + rng.randint(1050, 1200), rng.randint(20, 55), rng.choice([1200, 1800, 2400]))
        if rng.random() < (0.6 if weekend else 0.25):  # washing machine: heat, then tumble
            wash = base + rng.randint(480, 1140)
            burst(wash, 25, 1900)
            burst(wash + 25, 65, 250)
        if rng.random() < 0.3:  # dishwasher
            burst(base + rng.randint(1200, 1380), 70, 1100)
        if weekend and rng.random() < 0.4:  # oven
            burst(base + rng.randint(660, 780), 60, 2300)

    start = datetime(2025, 1, 1, tzinfo=UTC)
    return Dataset(f"synthetic household, seed {seed}, {days} days", start, tuple(max(0, w) for w in watts))


def uci_household(path: Path, min_days: int = 7) -> list[Dataset]:
    """The UCI "Individual household electric power consumption" data set (CC BY 4.0).

    One French household, one row a minute from December 2006 to November 2010. About 1%
    of the rows have no measurement (marked "?"). The truth has to be complete, so the
    file is cut at every missing minute and each run of at least `min_days` becomes a
    data set of its own, as if it were a separate meter.
    """
    runs: list[tuple[datetime, list[int]]] = []
    run: list[int] = []
    run_start: datetime | None = None
    expected: datetime | None = None

    with path.open(encoding="ascii") as rows:
        next(rows)  # header
        for row in rows:
            date, time, power = row.split(";", 3)[:3]
            moment = datetime.strptime(f"{date} {time}", "%d/%m/%Y %H:%M:%S").replace(tzinfo=UTC)
            if power == "?" or moment != expected:
                if run_start is not None:
                    runs.append((run_start, run))
                run, run_start = [], None
            if power != "?":
                if run_start is None:
                    run_start = moment
                whole, _, thousandths = power.partition(".")
                run.append(int(whole) * 1000 + int(thousandths.ljust(3, "0")[:3]))  # kW to W
            expected = moment + timedelta(minutes=1)
    if run_start is not None:
        runs.append((run_start, run))

    long_enough = [(start, watts) for start, watts in runs if len(watts) >= min_days * 1440]
    if not long_enough:
        raise ValueError(f"no run of {min_days} complete days found in {path}")
    return [Dataset(f"UCI household, run from {start:%Y-%m-%d}", start, tuple(watts)) for start, watts in long_enough]
