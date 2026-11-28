"""The data model: what goes in (readings, meters) and what comes out (steps, intervals)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import Enum, IntEnum
from fractions import Fraction
from typing import Literal


class Quality(IntEnum):
    """How much a value can be trusted. A larger number is worse, so `max()` gives the weakest."""

    MEASURED = 0
    """Both ends are readings; nothing was assumed."""
    INTERPOLATED = 1
    """A measured amount spread evenly over a short stretch between two readings."""
    ESTIMATED = 2
    """The same, over a stretch longer than `max_interpolation`: the total is exact, its timing is a guess."""
    SUSPECT = 3
    """There is a value, but the readings do not prove it: a jump larger than `max_rate`
    allows, or a rollover across an outage, where a reset could hide. The bounds cover
    every story that fits."""
    AMBIGUOUS = 4
    """Several amounts fit the readings (for example an unknown number of rollovers). No value, only bounds."""
    MISSING = 5
    """Nothing can be said: no readings, a reset, or a replaced meter."""

    def __str__(self) -> str:
        return self.name.lower()


class Cause(Enum):
    """Why a step between two readings got its value and quality."""

    NORMAL = "normal"
    ROLLOVER = "rollover"
    AMBIGUOUS_ROLLOVER = "ambiguous_rollover"
    DECREASE = "decrease"
    RESET = "reset"
    REPLACEMENT = "replacement"
    SPIKE = "spike"
    OVERLAP = "overlap"


def _utc(name: str, value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{name} must be a datetime, not {type(value).__name__}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(UTC)


def _exact(name: str, value: object) -> Decimal:
    # Floats are refused on purpose: 0.1 as a float is not 0.1, and the error would be silent.
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str)):
        raise TypeError(f"{name} must be a Decimal, int or str, not {type(value).__name__}")
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise ValueError(f"{name} {value!r} is not a number (use a point for decimals)") from None
    if not number.is_finite():
        raise ValueError(f"{name} must be a finite number")
    return number


@dataclass(frozen=True, slots=True)
class Reading:
    """One value read from a register, or the withdrawal of one.

    `measured_at` is when the register showed the value. `recorded_at` is when we learned
    about it. Keeping both is what makes "what did we know on that day" answerable.
    Leave `recorded_at` out and it is taken to be `measured_at`, which is fine for data that
    is loaded once and never corrected.

    A reading with `value=None` is a void: it withdraws whatever was recorded earlier for
    the same meter and moment. Readings are never changed or deleted, only superseded.
    """

    meter: str
    measured_at: datetime
    value: Decimal | None
    recorded_at: datetime = None  # type: ignore[assignment]  # left out: the moment it was measured
    source: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "measured_at", _utc("measured_at", self.measured_at))
        recorded_at = self.measured_at if self.recorded_at is None else _utc("recorded_at", self.recorded_at)
        object.__setattr__(self, "recorded_at", recorded_at)
        if not isinstance(self.source, str):
            raise TypeError(f"source must be a str, not {type(self.source).__name__}")
        if self.value is not None:
            value = _exact("value", self.value)
            if value < 0:
                raise ValueError("value must not be negative")
            object.__setattr__(self, "value", value)

    @classmethod
    def void(cls, meter: str, measured_at: datetime, recorded_at: datetime, source: str = "") -> Reading:
        """Withdraw the reading of `meter` at `measured_at`."""
        return cls(meter, measured_at, None, recorded_at, source)

    @property
    def is_void(self) -> bool:
        return self.value is None


@dataclass(frozen=True, slots=True)
class Meter:
    """A meter and what is known about it.

    kind: "cumulative" for a register that counts up, where each reading is the total so
        far. "interval" for a meter that reports the consumption of each period, where a
        reading at 10:15 with `period` of 15 minutes is what was used from 10:00 to 10:15.
    period: the length of time each reading of an interval meter covers.
    tolerance: how far the timestamp of an interval reading may be from the end of its
        period. Periods are taken to end on whole multiples of `period` counted from
        midnight UTC, 1 January 1970 (which is every quarter-hour for a 15-minute meter). A
        reading stamped within `tolerance` of such a moment is moved onto it; one further
        away is left where it is.
    rollover_at: the register returns to zero when it reaches this value (1000000 for six
        digits). Leave it out for a register that never wraps.
    max_rate: the most the meter can plausibly record in one hour, in output units (after
        `multiplier`). It is the only evidence that tells a rollover from a reset, so
        without it a decrease is reported as ambiguous instead of being guessed.
    multiplier: register units to output units (a transformer ratio, pulses to kWh).
    replaced_at: moments when the device was swapped. Consumption across a swap is unknown.
    reject_outliers: leave out readings that the readings around them prove wrong. It needs
        `max_rate` to know what a contradiction is.
    resets: whether the device can lose its count and start again from zero, as electronic
        meters do when they reboot. Set it to False for a mechanical register: a drop is
        then never read as a possible reset, only as a reading that is wrong.
    """

    id: str
    unit: str = ""
    rollover_at: Decimal | None = None
    max_rate: Decimal | None = None
    multiplier: Decimal = Decimal(1)
    replaced_at: tuple[datetime, ...] = ()
    reject_outliers: bool = True
    resets: bool = True
    kind: Literal["cumulative", "interval"] = "cumulative"
    period: timedelta | None = None
    tolerance: timedelta = timedelta(0)

    def __post_init__(self) -> None:
        if self.kind not in ("cumulative", "interval"):
            raise ValueError(f"kind must be 'cumulative' or 'interval', not {self.kind!r}")
        if self.kind == "interval":
            if self.period is None or self.period <= timedelta(0):
                raise ValueError("an interval meter needs a positive period")
            if self.rollover_at is not None or self.replaced_at:
                raise ValueError("rollover_at and replaced_at only apply to cumulative meters")
            if not timedelta(0) <= self.tolerance < self.period / 2:
                raise ValueError("tolerance must be at least zero and less than half the period")
        elif self.period is not None or self.tolerance:
            raise ValueError("period and tolerance only apply to interval meters")
        if self.rollover_at is not None:
            rollover_at = _exact("rollover_at", self.rollover_at)
            if rollover_at <= 0:
                raise ValueError("rollover_at must be positive")
            object.__setattr__(self, "rollover_at", rollover_at)
        if self.max_rate is not None:
            max_rate = _exact("max_rate", self.max_rate)
            if max_rate <= 0:
                raise ValueError("max_rate must be positive")
            object.__setattr__(self, "max_rate", max_rate)
        multiplier = _exact("multiplier", self.multiplier)
        if multiplier <= 0:
            raise ValueError("multiplier must be positive")
        object.__setattr__(self, "multiplier", multiplier)
        replaced = tuple(sorted(_utc("replaced_at", moment) for moment in self.replaced_at))
        object.__setattr__(self, "replaced_at", replaced)

    @classmethod
    def with_digits(cls, id: str, digits: int, **kwargs: object) -> Meter:
        """A meter whose register has `digits` digits before the decimal point."""
        if digits < 1:
            raise ValueError("digits must be at least 1")
        return cls(id, rollover_at=Decimal(10) ** digits, **kwargs)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class Step:
    """Consumption between two consecutive readings.

    `delta` is the consumption when the readings pin it down, otherwise None. `lower` and
    `upper` always hold: the true consumption lies between them (`upper=None` means no
    upper limit is known).

    `rejected` lists the readings left out between `start` and `end` (and, on the first and
    last step, any left out before the first or after the last reading that was kept).
    The step's total does not depend on them: it comes from the two readings that were kept.
    """

    meter: str
    start: datetime
    end: datetime
    delta: Fraction | None
    lower: Fraction
    upper: Fraction | None
    quality: Quality
    cause: Cause
    rejected: tuple[Reading, ...] = ()


@dataclass(frozen=True, slots=True)
class Interval:
    """Consumption in one cell of the grid.

    `value` is None unless the whole interval is covered by steps with a known delta.
    `lower` and `upper` are guaranteed for a register that only counts up: whatever
    happened between the readings, the true consumption is inside them. None means there
    is no limit on that side (`lower` is only ever None for a virtual meter that subtracts).
    `coverage` is the share of the interval's duration covered by steps with a known delta.
    """

    meter: str
    start: datetime
    end: datetime
    value: Fraction | None
    lower: Fraction | None
    upper: Fraction | None
    quality: Quality
    coverage: Fraction
    causes: frozenset[Cause]


@dataclass(frozen=True, slots=True)
class VirtualMeter:
    """A meter that is computed from others: a sum, a difference, or a share.

        VirtualMeter("building", {"floor 1": 1, "floor 2": 1})
        VirtualMeter("unmetered", {"main": 1, "floor 1": -1, "floor 2": -1})
        VirtualMeter("tenant A", {"main": "0.35"})

    Each cell is the same combination of the cells of its terms. It is only as good as its
    weakest term: it takes the worst quality, the smallest coverage, and has a value only
    where every term has one. Terms can be virtual meters themselves.
    """

    id: str
    terms: Mapping[str, Decimal] | tuple[tuple[str, Decimal], ...]
    unit: str = ""

    def __post_init__(self) -> None:
        pairs = self.terms.items() if isinstance(self.terms, Mapping) else self.terms
        terms = tuple(sorted((meter, _exact("coefficient", coefficient)) for meter, coefficient in pairs))
        if not terms:
            raise ValueError("a virtual meter needs at least one term")
        if len({meter for meter, _ in terms}) != len(terms):
            raise ValueError("a meter can appear only once in the terms")
        if any(coefficient == 0 for _, coefficient in terms):
            raise ValueError("a coefficient of zero does nothing; leave the term out")
        object.__setattr__(self, "terms", terms)

    @property
    def coefficients(self) -> tuple[tuple[str, Decimal], ...]:
        """The terms as (meter id, coefficient) pairs, sorted by meter id."""
        assert isinstance(self.terms, tuple)
        return self.terms
