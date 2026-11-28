"""Small builders shared by the tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from metervee import Reading

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def reading(
    minutes: int,
    value: int | str | Decimal | None,
    *,
    recorded: int = 0,
    source: str = "",
    meter: str = "m",
) -> Reading:
    """A reading `minutes` after T0, recorded `recorded` minutes after T0."""
    return Reading(meter, at(minutes), value if value is None else Decimal(value), at(recorded), source)
