"""The engine: readings in, consumption out."""

from __future__ import annotations

import itertools
from bisect import bisect_left, bisect_right, insort
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any, Literal

from . import accel
from .allocate import allocate
from .estimate import Profile
from .grid import Grid
from .model import Cause, Interval, Meter, Quality, Reading, Step, VirtualMeter
from .reconstruct import cannot_be_shown, reconstruct, snap, split_outliers
from .resolve import Strength, resolve, source_ranks, strength
from .tabular import intervals_to_columns

Gaps = Literal["even", "profile"]
Core = Literal["auto", "python", "compiled"]

_PROFILES_KEPT = 32
"""Gap profiles are costly to learn and are kept for reuse. This many at most, so that
asking with ever new `as_of` values does not grow the engine without limit."""

_COMPILED_FROM = 256
"""With "auto", inputs of at least this many readings go to the compiled core. Below it
the cost of handing the data over is larger than what the core saves."""

_CONTEXT = 10
"""Readings taken on each side of a window. What happens to a reading (is it an outlier,
does a rollover span an outage) depends on a few readings around it and on nothing
further away, so this much context gives the same steps as the whole history would."""


class _State:
    """The readings of one meter, and the view of them that answers are built from."""

    def __init__(self) -> None:
        self.all: set[Reading] = set()
        self.winners: dict[datetime, Reading] = {}
        self.times: list[datetime] = []  # moments whose winner is not a void, sorted
        self.version = 0


class Engine:
    """Holds the readings and answers questions about them.

    Readings are only ever added. Every answer is computed from the set of readings that
    were recorded up to `as_of`, so it does not matter in which order, in how many
    batches or how many times the readings arrived. Asking with an earlier `as_of` gives
    exactly what the engine would have answered at that moment.

    Adding a reading costs the same however long the history is, and so does asking about
    a window of time: only the readings in and around the window are looked at. Two
    kinds of question do look at the whole history: one with `as_of`, which has to work out
    what was known then, and the first one with `gaps="profile"` after a reading is added.

    When two readings claim the same moment, the one recorded last stands, and
    `source_priority` only settles readings recorded together. With `prefer="source"` it
    is the other way round: the source listed first stands, however late another arrives,
    and the recording time settles readings from the same source.

    `core` chooses between the pure-Python code and the compiled core (the optional
    `metervee-core` package). They give equal results. "auto" uses the compiled core for
    large inputs when it is installed.
    """

    def __init__(
        self,
        meters: Iterable[Meter | VirtualMeter],
        *,
        source_priority: Sequence[str] = (),
        prefer: Literal["latest", "source"] = "latest",
        core: Core = "auto",
    ) -> None:
        if prefer not in ("latest", "source"):
            raise ValueError(f"prefer must be 'latest' or 'source', not {prefer!r}")
        self._source_first = prefer == "source"
        if core not in ("auto", "python", "compiled"):
            raise ValueError(f"core must be 'auto', 'python' or 'compiled', not {core!r}")
        if core == "compiled" and not accel.available():
            raise RuntimeError("the compiled core is not installed: build it with `pip install ./rust`")
        self._core = core
        self._meters: dict[str, Meter] = {}
        self._virtual: dict[str, VirtualMeter] = {}
        for meter in meters:
            if meter.id in self._meters or meter.id in self._virtual:
                raise ValueError(f"meter {meter.id!r} is defined twice")
            if isinstance(meter, VirtualMeter):
                self._virtual[meter.id] = meter
            else:
                self._meters[meter.id] = meter
        self._check_virtual_meters()
        self._states = {meter_id: _State() for meter_id in self._meters}
        if isinstance(source_priority, str):
            raise TypeError("source_priority must be a list of source names, not a single string")
        self._source_priority = tuple(source_priority)
        self._rank = source_ranks(self._source_priority)
        self._profiles: dict[tuple[str, Grid, timedelta, datetime | None], tuple[int, Profile]] = {}

    def add(self, readings: Iterable[Reading] | Reading) -> int:
        """Add readings and return how many were new. Adding the same reading twice changes nothing."""
        batch = [readings] if isinstance(readings, Reading) else list(readings)
        for reading in batch:
            self._state(reading.meter)  # refuse the whole batch before taking any of it
        added = 0
        for reading in batch:
            state = self._state(reading.meter)
            if reading in state.all:
                continue
            state.all.add(reading)
            state.version += 1
            added += 1
            current = state.winners.get(reading.measured_at)
            if current is not None and self._strength(reading) < self._strength(current):
                continue
            state.winners[reading.measured_at] = reading
            was_listed = current is not None and not current.is_void
            if was_listed and reading.is_void:
                del state.times[bisect_left(state.times, reading.measured_at)]
            elif not was_listed and not reading.is_void:
                insort(state.times, reading.measured_at)
        return added

    def readings(self, meter: str, *, as_of: datetime | None = None) -> tuple[Reading, ...]:
        """The reading that stands for each moment, after conflicts and voids, sorted by time."""
        state = self._state(meter)
        if as_of is None:
            return tuple(state.winners[moment] for moment in state.times)
        return self._resolve(state, _aware("as_of", as_of))

    def steps(
        self,
        meter: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        as_of: datetime | None = None,
    ) -> tuple[Step, ...]:
        """Consumption between each pair of consecutive readings.

        Over the whole history, or with `start` and `end` only the steps that touch that
        window, which looks at nothing but the readings around it.
        """
        self._state(meter)
        if as_of is not None:
            as_of = _aware("as_of", as_of)
        if start is None or end is None:
            return self._reconstruct(self._meters[meter], self.readings(meter, as_of=as_of))
        nearby = self._readings_around(meter, start, end, as_of)
        steps = self._reconstruct(self._meters[meter], nearby)
        return tuple(step for step in steps if step.end > start and step.start < end)

    def rejected(
        self,
        meter: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        as_of: datetime | None = None,
    ) -> tuple[Reading, ...]:
        """The readings that were left out, over the whole history or measured within [start, end)."""
        if start is not None and end is not None:
            found = (reading for step in self.steps(meter, start, end, as_of=as_of) for reading in step.rejected)
            return tuple(reading for reading in found if start <= reading.measured_at < end)
        steps = self.steps(meter, as_of=as_of)
        if steps or self._meters[meter].kind == "interval":
            return tuple(reading for step in steps for reading in step.rejected)
        # With fewer than two readings kept there is no step to carry the rejected ones.
        return split_outliers(self._meters[meter], self.readings(meter, as_of=as_of))[1]

    def intervals(
        self,
        meter: str,
        start: datetime,
        end: datetime,
        grid: Grid | str,
        *,
        as_of: datetime | None = None,
        max_interpolation: timedelta | None = None,
        gaps: Gaps = "even",
    ) -> tuple[Interval, ...]:
        """Consumption for every grid cell that begins in [start, end).

        A stretch between two readings longer than `max_interpolation` (twice the grid
        step unless given) is marked ESTIMATED instead of INTERPOLATED.

        `gaps` chooses how the energy of an ESTIMATED stretch is placed in time: "even"
        spreads it evenly, "profile" follows the meter's usual shape for that time of day
        and kind of day, learnt from everything it measured up to `as_of`. Either way the
        total of the stretch and the bounds of each cell are the same.

        `meter` can be a virtual meter, in which case its terms are computed and combined.
        """
        if gaps not in ("even", "profile"):
            raise ValueError(f"gaps must be 'even' or 'profile', not {gaps!r}")
        if meter not in self._virtual:
            self._state(meter)
        if as_of is not None:
            as_of = _aware("as_of", as_of)
        grid = _grid(grid)
        if max_interpolation is None:
            max_interpolation = 2 * grid.step
        cells = tuple(grid.cells(start, end))
        return self._intervals(meter, cells, grid, as_of, max_interpolation, gaps)

    def total(self, meter: str, start: datetime, end: datetime, *, as_of: datetime | None = None) -> Interval:
        """Consumption between any two moments, as one interval with its own quality and bounds."""
        return self.totals(meter, [start, end], as_of=as_of)[0]

    def totals(
        self,
        meter: str,
        edges: Sequence[datetime],
        *,
        as_of: datetime | None = None,
        max_interpolation: timedelta | None = None,
    ) -> tuple[Interval, ...]:
        """Consumption between each pair of consecutive `edges`: months, billing periods, anything.

            engine.totals("water", month_edges(start, end, "Europe/Bucharest"))

        Each total is computed from the readings, not by adding up smaller cells, so its
        bounds are as tight as the readings allow: a gap that lies wholly inside a period
        is known exactly, and only what crosses an edge has to be split. That part is split
        evenly, and is marked ESTIMATED when the stretch it comes from is longer than
        `max_interpolation` (twice the shortest period unless given).
        """
        edges = [_aware("edges", edge) for edge in edges]
        if len(edges) < 2 or any(later <= earlier for earlier, later in itertools.pairwise(edges)):
            raise ValueError("edges must be at least two moments in increasing order")
        if meter not in self._virtual:
            self._state(meter)
        if as_of is not None:
            as_of = _aware("as_of", as_of)
        cells = tuple(itertools.pairwise(edges))
        if max_interpolation is None:
            max_interpolation = 2 * min(end - start for start, end in cells)
        return self._intervals(meter, cells, _NO_GRID, as_of, max_interpolation, "even")

    def explain(self, meter: str, start: datetime, end: datetime, *, as_of: datetime | None = None) -> list[str]:
        """In plain words, what the consumption between `start` and `end` rests on.

        One line for each stretch between two readings that touches the window, and one for
        each reading that was left out, with the reason.
        """
        self._state(meter)  # refuses unknown and virtual meters
        config = self._meters[meter]
        lines = []
        for step in self.steps(meter, start, end, as_of=as_of):
            length = (step.end - step.start) // timedelta(minutes=1)
            span = f"{step.start:%Y-%m-%d %H:%M} to {step.end:%Y-%m-%d %H:%M} UTC ({length} min)"
            amount = "no value" if step.delta is None else f"{float(step.delta):g}"
            if step.lower != step.delta or step.upper != step.delta:
                upper = "no upper limit" if step.upper is None else f"{float(step.upper):g}"
                amount += f", certainly between {float(step.lower):g} and {upper}"
            lines.append(f"{span}: {amount}; {step.quality}, {_WHY[step.cause]}")
            for reading in step.rejected:
                if cannot_be_shown(config, reading):
                    why = "the register cannot show this value"
                elif config.kind == "interval":
                    why = "a second reading for the same period"
                else:
                    why = "it contradicts the readings around it"
                lines.append(f"  left out {reading.value} read at {reading.measured_at:%Y-%m-%d %H:%M} UTC: {why}")
        return lines

    def table(
        self,
        meter: str,
        start: datetime,
        end: datetime,
        grid: Grid | str,
        *,
        places: int,
        as_of: datetime | None = None,
        max_interpolation: timedelta | None = None,
        gaps: Gaps = "even",
    ) -> dict[str, list[Any]]:
        """The same cells as `intervals`, as columns rounded to `places` decimals.

        It returns exactly `intervals_to_columns(self.intervals(...), places=places)`: values
        rounded so that they still add up, bounds rounded outwards. Use it for large
        windows: with the compiled core no object is built per cell, which makes it several
        times faster than going through `intervals`.
        """
        if gaps not in ("even", "profile"):
            raise ValueError(f"gaps must be 'even' or 'profile', not {gaps!r}")
        if places < 0:
            raise ValueError("places must not be negative")
        if meter not in self._virtual:
            self._state(meter)
        if as_of is not None:
            as_of = _aware("as_of", as_of)
        grid = _grid(grid)
        if max_interpolation is None:
            max_interpolation = 2 * grid.step
        cells = tuple(grid.cells(start, end))
        if cells and gaps == "even" and meter in self._meters:
            nearby = self._readings_around(meter, cells[0][0], cells[-1][1], as_of)
            if self._compiled(nearby):
                columns = accel.table(self._meters[meter], nearby, cells, max_interpolation, places)
                if columns is not None:
                    return columns
        return intervals_to_columns(self._intervals(meter, cells, grid, as_of, max_interpolation, gaps), places=places)

    def _intervals(
        self,
        meter: str,
        cells: tuple[tuple[datetime, datetime], ...],
        grid: Grid,
        as_of: datetime | None,
        max_interpolation: timedelta,
        gaps: Gaps,
    ) -> tuple[Interval, ...]:
        if meter in self._virtual:
            terms = [
                (coefficient, self._intervals(term, cells, grid, as_of, max_interpolation, gaps))
                for term, coefficient in self._flat[meter]
            ]
            return tuple(
                _combine(meter, [(coefficient, intervals[index]) for coefficient, intervals in terms])
                for index in range(len(cells))
            )
        if not cells:
            self._state(meter)
            return ()
        config = self._meters[meter]
        nearby = self._readings_around(meter, cells[0][0], cells[-1][1], as_of)
        if gaps == "even" and self._compiled(nearby):
            return accel.intervals(config, nearby, cells, max_interpolation)
        profile = self._profile(meter, grid, max_interpolation, as_of) if gaps == "profile" else None
        return allocate(meter, self._reconstruct(config, nearby), cells, max_interpolation, profile)

    def _readings_around(self, meter: str, start: datetime, end: datetime, as_of: datetime | None) -> list[Reading]:
        """The readings that decide the steps touching [start, end): those in it and a few on each side."""
        state = self._state(meter)
        if as_of is None:
            times: Sequence[datetime] = state.times
            winners = state.winners
        else:
            resolved = self._resolve(state, as_of)
            times = [reading.measured_at for reading in resolved]
            winners = {reading.measured_at: reading for reading in resolved}
        config = self._meters[meter]
        # An interval reading after the window can still cover part of it.
        reach = config.period + config.tolerance if config.period is not None else timedelta(0)
        first = bisect_right(times, start) - 1
        last = bisect_left(times, end + reach) + 1
        # Context is counted in readings that take part in the decisions. One the register
        # cannot show is thrown out before any of them, and interval readings that land on
        # the same period count as the one that stands.
        needed = _CONTEXT
        while first > 0 and needed > 0:
            first -= 1
            needed -= self._counts_as_context(config, winners, times, first)
        while first > 0 and not self._counts_as_context(config, winners, times, first):
            first -= 1
        needed = _CONTEXT
        while last < len(times) and needed > 0:
            needed -= self._counts_as_context(config, winners, times, last)
            last += 1
        return [winners[moment] for moment in times[max(first, 0) : last]]

    @staticmethod
    def _counts_as_context(
        config: Meter, winners: dict[datetime, Reading], times: Sequence[datetime], index: int
    ) -> bool:
        reading = winners[times[index]]
        if config.kind == "interval":
            assert config.period is not None
            ends_at = snap(times[index], config.period, config.tolerance)
            return index == 0 or snap(times[index - 1], config.period, config.tolerance) != ends_at
        return not cannot_be_shown(config, reading)

    def _compiled(self, readings: Sequence[Reading]) -> bool:
        if self._core == "auto":
            return accel.available() and len(readings) >= _COMPILED_FROM
        return self._core == "compiled"

    def _reconstruct(self, meter: Meter, readings: Sequence[Reading]) -> tuple[Step, ...]:
        if self._compiled(readings):
            return accel.reconstruct(meter, readings)
        return reconstruct(meter, readings)

    def _profile(self, meter: str, grid: Grid, max_interpolation: timedelta, as_of: datetime | None) -> Profile | None:
        state = self._state(meter)
        key = (meter, grid, max_interpolation, as_of)
        cached = self._profiles.get(key)
        if cached is not None and cached[0] == state.version:
            return cached[1]
        steps = self.steps(meter, as_of=as_of)
        if not steps:
            return None
        history = allocate(meter, steps, grid.cells(steps[0].start, steps[-1].end), max_interpolation)
        profile = Profile(grid, (cell for cell in history if cell.quality is Quality.MEASURED))
        if len(self._profiles) >= _PROFILES_KEPT:
            del self._profiles[next(iter(self._profiles))]  # the oldest one
        self._profiles[key] = (state.version, profile)
        return profile

    def _strength(self, reading: Reading) -> Strength:
        return strength(reading, self._rank, self._source_first)

    def _resolve(self, state: _State, as_of: datetime) -> tuple[Reading, ...]:
        return resolve(state.all, as_of=as_of, source_priority=self._source_priority, source_first=self._source_first)

    def _state(self, meter: str) -> _State:
        try:
            return self._states[meter]
        except KeyError:
            if meter in self._virtual:
                raise KeyError(f"{meter!r} is a virtual meter: it has no readings of its own") from None
            raise KeyError(f"unknown meter {meter!r}; pass it to Engine(meters=...) first") from None

    def _check_virtual_meters(self) -> None:
        """Refuse virtual meters that cannot be computed, and work out what each one is made of.

        A virtual meter is flattened into a combination of real meters, with the
        coefficients of a meter that is reached by several paths added up. So in
        `unmetered = main - floors`, `floors = floor 1 + floor 2`, each real meter enters
        once, and a meter that cancels out does not enter at all. That keeps the bounds as
        tight as the arithmetic allows.
        """
        self._flat: dict[str, tuple[tuple[str, Fraction], ...]] = {}

        def flatten(meter: str, path: tuple[str, ...]) -> dict[str, Fraction]:
            if meter in path:
                raise ValueError(f"virtual meters refer to each other in a circle: {' -> '.join((*path, meter))}")
            total: dict[str, Fraction] = {}
            for term, coefficient in self._virtual[meter].coefficients:
                if term in self._virtual:
                    parts = flatten(term, (*path, meter))
                elif term in self._meters:
                    parts = {term: Fraction(1)}
                else:
                    raise ValueError(f"virtual meter {meter!r} uses unknown meter {term!r}")
                for real, share in parts.items():
                    total[real] = total.get(real, Fraction(0)) + Fraction(coefficient) * share
            return total

        for meter in self._virtual:
            parts = {real: coefficient for real, coefficient in flatten(meter, ()).items() if coefficient}
            if not parts:
                raise ValueError(f"the terms of virtual meter {meter!r} cancel out: nothing is left to compute")
            units = {self._meters[real].unit for real in parts} - {""}
            if len(units) > 1:
                raise ValueError(f"virtual meter {meter!r} mixes units: {', '.join(sorted(units))}")
            declared = self._virtual[meter].unit
            if declared and units and declared not in units:
                raise ValueError(
                    f"virtual meter {meter!r} is declared in {declared} but is made of meters in {units.pop()}"
                )
            self._flat[meter] = tuple(sorted(parts.items()))


_NO_GRID = Grid(timedelta(days=1))
"""Stands in where a grid is expected but the cells are given: totals have no gap profile."""

_WHY = {
    Cause.NORMAL: "the difference between two readings",
    Cause.ROLLOVER: "the register wrapped past its last digit",
    Cause.AMBIGUOUS_ROLLOVER: "the register may have wrapped more than once in this time",
    Cause.DECREASE: "the register went down and no max_rate says whether it wrapped or was reset",
    Cause.RESET: "the register went down and nothing fits across it: a reset, or a wrong reading",
    Cause.REPLACEMENT: "the device was replaced in this time",
    Cause.SPIKE: "more than max_rate allows",
    Cause.OVERLAP: "this reading's period overlaps the one before",
}


def _grid(grid: Grid | str) -> Grid:
    """A grid, or a step such as "15min" for a grid in UTC."""
    return Grid.parse(grid) if isinstance(grid, str) else grid


def _aware(name: str, moment: datetime) -> datetime:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return moment


def _combine(meter: str, parts: list[tuple[Fraction, Interval]]) -> Interval:
    """One cell of a virtual meter from the same cell of each of its terms."""
    value: Fraction | None = Fraction(0)
    lower: Fraction | None = Fraction(0)
    upper: Fraction | None = Fraction(0)
    causes: set[Cause] = set()
    for coefficient, cell in parts:
        value = None if value is None or cell.value is None else value + coefficient * cell.value
        # Subtracting a term turns its upper bound into our lower bound, and the reverse.
        low, high = (cell.lower, cell.upper) if coefficient > 0 else (cell.upper, cell.lower)
        lower = None if lower is None or low is None else lower + coefficient * low
        upper = None if upper is None or high is None else upper + coefficient * high
        causes |= cell.causes
    first = parts[0][1]
    return Interval(
        meter=meter,
        start=first.start,
        end=first.end,
        value=value,
        lower=lower,
        upper=upper,
        quality=max(cell.quality for _, cell in parts),
        coverage=min(cell.coverage for _, cell in parts),
        causes=frozenset(causes),
    )
