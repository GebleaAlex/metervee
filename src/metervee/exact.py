"""Turning exact fractions into decimals without losing the total."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, Context, Decimal
from fractions import Fraction
from math import floor

_EXACT = Context(prec=MAX_PREC, Emax=MAX_EMAX, Emin=MIN_EMIN)


def units(count: int, places: int) -> Decimal:
    """`count` units of 10^-places as a decimal, exactly.

    The caller's decimal context is not used: a short precision set elsewhere in the
    program must not round a result here.
    """
    return Decimal(count).scaleb(-places, context=_EXACT)


def to_decimal(value: Fraction, places: int) -> Decimal:
    """Round one value to `places` decimals, half to even."""
    _check(places)
    return units(round(value * 10**places), places)


def quantize(values: Sequence[Fraction | None], places: int) -> list[Decimal | None]:
    """Round every value to `places` decimals so that they still add up.

    Rounding each value on its own lets the errors pile up: a thousand intervals can end
    up a few units away from the total they came from. Here the rounded values always sum
    to the rounded total. Each value is rounded down, then the units still owed go to the
    values that lost the most (the largest-remainder method). None stays None.
    """
    _check(places)
    scale = 10**places
    present = [(index, value * scale) for index, value in enumerate(values) if value is not None]
    floors = {index: floor(scaled) for index, scaled in present}
    owed = round(sum((scaled for _, scaled in present), Fraction(0))) - sum(floors.values())
    by_loss = sorted(present, key=lambda item: (-(item[1] - floors[item[0]]), item[0]))
    for index, _ in by_loss[:owed]:
        floors[index] += 1
    return [None if index not in floors else units(floors[index], places) for index in range(len(values))]


def _check(places: int) -> None:
    if places < 0:
        raise ValueError("places must not be negative")
