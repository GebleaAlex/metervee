"""The optional compiled core.

`metervee_core` is a Rust port of the hot paths (`reconstruct`, `allocate` and the
rounding of `intervals_to_columns`) with the same exact arithmetic. When it is installed
the engine uses it for large inputs. The pure-Python code stays the reference: the test
suite checks that both give equal results.
"""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any

from .exact import units
from .model import Cause, Interval, Meter, Quality, Reading, Step

try:
    _core: Any = importlib.import_module("metervee_core")
except ImportError:
    _core = None

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)
_QUALITIES = tuple(Quality)
# The order is the numbering used by the compiled core.
_CAUSES = (
    Cause.NORMAL,
    Cause.ROLLOVER,
    Cause.AMBIGUOUS_ROLLOVER,
    Cause.DECREASE,
    Cause.RESET,
    Cause.REPLACEMENT,
    Cause.SPIKE,
    Cause.OVERLAP,
)
# Every combination of causes, decoded once: as a set, and as the text used in tables.
_CAUSE_SETS = tuple(frozenset(cause for bit, cause in enumerate(_CAUSES) if bits >> bit & 1) for bits in range(256))
_CAUSE_TEXT = tuple(",".join(sorted(cause.value for cause in causes)) for causes in _CAUSE_SETS)
_QUALITY_TEXT = tuple(quality.name.lower() for quality in _QUALITIES)

_Pair = tuple[int, int]


def available() -> bool:
    """Whether the compiled core is installed."""
    return _core is not None


def _micros(moment: datetime) -> int:
    return (moment - _EPOCH) // _MICROSECOND


def _moment(micros: int) -> datetime:
    return _EPOCH + timedelta(microseconds=micros)


def _pair(number: Decimal | None) -> _Pair | None:
    return None if number is None else number.as_integer_ratio()


def _fraction(pair: _Pair | None) -> Fraction | None:
    return None if pair is None else Fraction(*pair)


_I64_MAX = 2**63 - 1


def _span(length: timedelta) -> int:
    """A duration in microseconds, capped at what the core can hold (about 292,000 years)."""
    return min(length // _MICROSECOND, _I64_MAX)


def _inputs(meter: Meter, readings: Sequence[Reading]) -> tuple[list[int], list[_Pair], dict[str, Any]]:
    if any(reading.value is None for reading in readings):
        raise ValueError("voids must be resolved before reconstruction")
    times = [_micros(reading.measured_at) for reading in readings]
    values = [reading.value.as_integer_ratio() for reading in readings if reading.value is not None]
    settings = {
        "rollover_at": _pair(meter.rollover_at),
        "max_rate": _pair(meter.max_rate),
        "multiplier": _pair(meter.multiplier),
        "replaced_at": [_micros(moment) for moment in meter.replaced_at],
        "reject_outliers": meter.reject_outliers,
        "resets": meter.resets,
        "period": None if meter.period is None else meter.period // _MICROSECOND,
        "tolerance": meter.tolerance // _MICROSECOND,
    }
    return times, values, settings


def _spans(cells: Sequence[tuple[datetime, datetime]]) -> list[tuple[int, int]]:
    return [(_micros(start), _micros(end)) for start, end in cells]


def reconstruct(meter: Meter, readings: Sequence[Reading]) -> tuple[Step, ...]:
    """The compiled equivalent of `metervee.reconstruct.reconstruct`."""
    times, values, settings = _inputs(meter, readings)
    steps = []
    for start, end, delta, lower, upper, quality, cause, rejected in _core.reconstruct(times, values, settings):
        steps.append(
            Step(
                meter.id,
                _moment(start),
                _moment(end),
                _fraction(delta),
                Fraction(*lower),
                _fraction(upper),
                _QUALITIES[quality],
                _CAUSES[cause],
                tuple(readings[index] for index in rejected),
            )
        )
    return tuple(steps)


def intervals(
    meter: Meter,
    readings: Sequence[Reading],
    cells: Sequence[tuple[datetime, datetime]],
    max_interpolation: timedelta,
) -> tuple[Interval, ...]:
    """The compiled equivalent of `reconstruct` followed by an even `allocate`."""
    times, values, settings = _inputs(meter, readings)
    rows = _core.intervals(times, values, _spans(cells), _span(max_interpolation), settings)
    result = []
    for (start, end), (value, lower, upper, quality, covered, causes) in zip(cells, rows, strict=True):
        result.append(
            Interval(
                meter=meter.id,
                start=start,
                end=end,
                value=_fraction(value),
                lower=Fraction(*lower),
                upper=_fraction(upper),
                quality=_QUALITIES[quality],
                coverage=Fraction(covered, (end - start) // _MICROSECOND),
                causes=_CAUSE_SETS[causes],
            )
        )
    return tuple(result)


def table(
    meter: Meter,
    readings: Sequence[Reading],
    cells: Sequence[tuple[datetime, datetime]],
    max_interpolation: timedelta,
    places: int,
) -> dict[str, list[Any]] | None:
    """The compiled equivalent of `intervals_to_columns(intervals(...), places=places)`.

    No object is built per cell on the way: the core hands back whole columns. Returns
    None when a number is too large for the core's 64-bit columns, and the caller then
    takes the reference path, which has no such limit.
    """
    if places < 0:
        raise ValueError("places must not be negative")
    if places > 18:
        return None  # 10^places no longer fits in the core's 64-bit columns
    times, values, settings = _inputs(meter, readings)
    columns = _core.table(times, values, _spans(cells), _span(max_interpolation), places, settings)
    if columns is None:
        return None
    value, lower, upper, quality, coverage, causes = columns
    return {
        "meter": [meter.id] * len(cells),
        "start": [start for start, _ in cells],
        "end": [end for _, end in cells],
        "value": [None if count is None else units(count, places) for count in value],
        "lower": [units(count, places) for count in lower],
        "upper": [None if count is None else units(count, places) for count in upper],
        "quality": [_QUALITY_TEXT[code] for code in quality],
        "coverage": coverage,
        "causes": [_CAUSE_TEXT[bits] for bits in causes],
    }
