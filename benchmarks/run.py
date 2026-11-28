"""Damage a meter's data in known ways and score how well consumption is recovered.

python -m benchmarks.run                       # the synthetic household
python -m benchmarks.run --uci path/to/household_power_consumption.txt
"""

from __future__ import annotations

import argparse
import itertools
import random
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from functools import partial
from pathlib import Path
from typing import Literal

from metervee import Engine, Grid, Interval, Meter, Quality

from .damage import WRAP_WH, Raw, as_readings, corrupt_values, drop_gaps, read_register, true_cumulative_wh
from .datasets import Dataset, synthetic_household, uci_household
from .naive import naive_cells

CELL = 15
"""Minutes per grid cell, and between two readings of the simulated meter."""

METER = Meter.with_digits("m", 4, unit="kWh", max_rate=Decimal(15))
"""What the engine is told about the meter: four digits, and it cannot exceed 15 kW."""


@dataclass(frozen=True)
class Score:
    """How one pipeline did on one scenario, as raw sums in Wh so that runs can be added up."""

    cells: int = 0
    true_wh: Fraction = Fraction(0)
    """The real energy of all cells."""
    reported_wh: Fraction = Fraction(0)
    """The real energy of the cells the pipeline gave a trusted value for."""
    net_wh: Fraction = Fraction(0)
    """Reported minus real energy over those cells: what a total would be off by."""
    absolute_wh: Fraction = Fraction(0)
    """Sum of |reported - real| over those cells: how wrong the individual cells are."""
    unflagged_wh: Fraction = Fraction(0)
    """The part of `absolute_wh` in cells presented as measured, with no warning attached."""
    unflagged_wrong: int = 0
    """Number of cells presented as measured whose value is not the real one."""
    bounded: int = 0
    """Cells with finite bounds (metervee only)."""
    holding: int = 0
    """Of those, the cells whose bounds contain the real value."""

    def __add__(self, other: Score) -> Score:
        return Score(*(getattr(self, name) + getattr(other, name) for name in self.__dataclass_fields__))

    def share(self, name: str) -> Fraction:
        """One of the sums as a share of the real energy."""
        return Fraction(getattr(self, name)) / self.true_wh

    @property
    def bounds_hold(self) -> Fraction | None:
        return Fraction(self.holding, self.bounded) if self.bounded else None


def scenarios(dataset: Dataset, seed: int) -> dict[str, list[Raw]]:
    """The same meter read every 15 minutes, with different things going wrong."""
    cumulative = true_cumulative_wh(dataset)
    first = (-dataset.start.minute) % CELL
    # Start the register so that it wraps once, a third of the way through.
    read = partial(read_register, cumulative, first=first, every=CELL, start_at_wh=WRAP_WH - cumulative[-1] // 3)
    rng = random.Random(seed)
    clean = read()
    # About one device reset a quarter, and at least one.
    count = max(1, round(dataset.minutes / 1440 / 90))
    resets = sorted(rng.sample(range(first + CELL, dataset.minutes - CELL), count))
    with_resets = read(resets=resets)
    return {
        "clean, one rollover": clean,
        "5% of readings lost": drop_gaps(clean, random.Random(seed + 1), 0.05),
        "0.5% of readings garbage": corrupt_values(clean, random.Random(seed + 2), 0.005),
        "device resets": with_resets,
        "all of the above": corrupt_values(
            drop_gaps(with_resets, random.Random(seed + 1), 0.05), random.Random(seed + 2), 0.005
        ),
    }


def truth_per_cell(dataset: Dataset) -> tuple[list[int], list[int]]:
    """Cell boundaries in minutes, and the true Wh used in each cell."""
    cumulative = true_cumulative_wh(dataset)
    first = (-dataset.start.minute) % CELL
    boundaries = list(range(first, dataset.minutes + 1, CELL))
    return boundaries, [cumulative[b] - cumulative[a] for a, b in itertools.pairwise(boundaries)]


def run_metervee(
    dataset: Dataset, raws: Sequence[Raw], boundaries: Sequence[int], gaps: Literal["even", "profile"]
) -> tuple[Interval, ...]:
    engine = Engine([METER])
    engine.add(as_readings(dataset, raws))
    start = dataset.start + timedelta(minutes=boundaries[0])
    end = dataset.start + timedelta(minutes=boundaries[-1])
    return engine.intervals("m", start, end, Grid.parse(f"{CELL}min"), gaps=gaps)


def score_metervee(cells: Sequence[Interval], truth_wh: Sequence[int]) -> Score:
    reported = net = absolute = unflagged = Fraction(0)
    wrong = bounded = holding = 0
    for cell, true_wh in zip(cells, truth_wh, strict=True):
        if cell.lower is not None and cell.upper is not None:
            bounded += 1
            holding += cell.lower * 1000 <= true_wh <= cell.upper * 1000
        if cell.value is None or cell.quality > Quality.ESTIMATED:
            continue
        error = cell.value * 1000 - true_wh
        reported += true_wh
        net += error
        absolute += abs(error)
        if cell.quality is Quality.MEASURED and error:
            unflagged += abs(error)
            wrong += 1
    return Score(len(truth_wh), Fraction(sum(truth_wh)), reported, net, absolute, unflagged, wrong, bounded, holding)


def score_naive(cells: Sequence[Fraction | None], truth_wh: Sequence[int]) -> Score:
    reported = net = absolute = Fraction(0)
    wrong = 0
    for value, true_wh in zip(cells, truth_wh, strict=True):
        if value is None:
            continue
        error = value - true_wh
        reported += true_wh
        net += error
        absolute += abs(error)
        wrong += bool(error)
    return Score(len(truth_wh), Fraction(sum(truth_wh)), reported, net, absolute, absolute, wrong)


def percent(share: Fraction | None, digits: int = 2, signed: bool = False) -> str:
    if share is None:
        return "n/a"
    return f"{float(share) * 100:{'+' if signed else ''}.{digits}f}%"


def holding(score: Score) -> str:
    """Share of cells whose bounds hold. Never shown as 100% unless every one of them does."""
    if not score.bounded:
        return "n/a"
    if score.holding == score.bounded:
        return "100%"
    return f"{score.holding:,} of {score.bounded:,}"


def table(results: dict[str, dict[str, Score]]) -> str:
    lines = [
        "| Scenario | Pipeline | Energy in trusted cells | Net error | Cell error "
        "| Unflagged error | Wrong cells shown as measured | Bounds hold |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for scenario, by_pipeline in results.items():
        for pipeline, s in by_pipeline.items():
            lines.append(
                f"| {scenario} | {pipeline} | {percent(s.share('reported_wh'))} "
                f"| {percent(s.share('net_wh'), signed=True)} | {percent(s.share('absolute_wh'))} "
                f"| {percent(s.share('unflagged_wh'))} | {s.unflagged_wrong:,} of {s.cells:,} "
                f"| {holding(s)} |"
            )
    return "\n".join(lines)


def run(datasets: Sequence[Dataset], seed: int = 1) -> dict[str, dict[str, Score]]:
    """Score every pipeline on every scenario, summed over the data sets."""
    results: dict[str, dict[str, Score]] = {}
    for index, dataset in enumerate(datasets):
        boundaries, truth_wh = truth_per_cell(dataset)
        for name, raws in scenarios(dataset, seed + 1000 * index).items():
            scores = {
                "naive": score_naive(naive_cells(raws, boundaries), truth_wh),
                "metervee": score_metervee(run_metervee(dataset, raws, boundaries, "even"), truth_wh),
                "metervee, profile": score_metervee(run_metervee(dataset, raws, boundaries, "profile"), truth_wh),
            }
            totals = results.setdefault(name, {})
            for pipeline, score in scores.items():
                totals[pipeline] = totals.get(pipeline, Score()) + score
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--uci", type=Path, help="path to household_power_consumption.txt")
    parser.add_argument("--days", type=int, default=365, help="length of the synthetic data set")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()

    datasets = uci_household(args.uci) if args.uci else [synthetic_household(args.seed, args.days)]
    started = time.perf_counter()
    results = run(datasets, args.seed)
    minutes = sum(dataset.minutes for dataset in datasets)
    kwh = sum(true_cumulative_wh(dataset)[-1] for dataset in datasets) / 1000
    name = datasets[0].name if len(datasets) == 1 else f"UCI household, {len(datasets)} complete runs of a week or more"
    print(f"Data set: {name}")
    print(f"{minutes:,} minutes ({minutes / 1440:,.0f} days), {kwh:,.1f} kWh, {CELL}-minute cells\n")
    print(table(results))
    print(f"\n{time.perf_counter() - started:.1f} s")


if __name__ == "__main__":
    main()
