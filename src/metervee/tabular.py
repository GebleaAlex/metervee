"""In and out of tables, without depending on any table library.

The exchange format is a plain mapping of column name to list of values, which is what
data frame libraries already speak:

    readings = readings_from_columns(frame.to_dict(as_series=False))   # polars
    readings = readings_from_columns(frame.to_dict("list"))            # pandas
    readings = readings_from_columns(table.to_pydict())                # pyarrow

    polars.DataFrame(intervals_to_columns(cells, places=3))
    pandas.DataFrame(intervals_to_columns(cells, places=3))
    pyarrow.table(intervals_to_columns(cells, places=3))
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from math import ceil, floor
from typing import Any, Literal

from .exact import quantize, units
from .model import Interval, Reading


def readings_from_columns(
    columns: Mapping[str, Sequence[Any]],
    *,
    meter: str | None = None,
    source: str = "",
    floats: Literal["refuse", "shortest"] = "refuse",
) -> list[Reading]:
    """Build readings from columns named `measured_at`, `value` and optionally `meter`, `recorded_at`, `source`.

    Without a `meter` column, pass `meter=`. A missing value (None, or NaN in a float
    column) is a void.

    Without a `recorded_at` column, a reading counts as recorded when it was measured.
    That is fine for a first load, but it gives up the history: `as_of` cannot tell a
    reading that arrived late from one that arrived on time, and a correction loaded this
    way ties with the reading it corrects. Stamp the time of arrival when you have it.

    Tables often hold values as floats, which cannot represent most decimals. They are
    refused unless `floats="shortest"`, which reads each float as the shortest decimal
    that rounds to it (0.1 stays 0.1). That is what the number looked like when it was
    typed or printed, and it is the right choice for data that started out as decimals.
    """
    if floats not in ("refuse", "shortest"):
        raise ValueError(f"floats must be 'refuse' or 'shortest', not {floats!r}")
    for name in ("measured_at", "value"):
        if name not in columns:
            raise ValueError(f"missing column {name!r}")
    if meter is None and "meter" not in columns:
        raise ValueError("pass meter=... or provide a 'meter' column")

    measured = columns["measured_at"]
    count = len(measured)
    for name, column in columns.items():
        if len(column) != count:
            raise ValueError(f"column {name!r} has {len(column)} rows, 'measured_at' has {count}")

    readings = []
    for row in range(count):
        value = columns["value"][row]
        if isinstance(value, float) and value != value:
            value = None  # NaN is how float columns say "missing"
        if isinstance(value, float):
            if floats == "refuse":
                raise TypeError(
                    f"row {row}: value {value!r} is a float; "
                    "pass floats='shortest' to read it as the decimal it prints as"
                )
            value = Decimal(repr(float(value)))  # float(): numpy scalars print differently
        readings.append(
            Reading(
                meter if meter is not None else columns["meter"][row],
                _moment(measured[row]),
                value,
                _moment(columns["recorded_at"][row]) if "recorded_at" in columns else _moment(measured[row]),
                columns["source"][row] if "source" in columns else source,
            )
        )
    return readings


def intervals_to_columns(intervals: Sequence[Interval], *, places: int | None = None) -> dict[str, list[Any]]:
    """Columns for a table of intervals.

    With `places`, values are decimals rounded so that they still add up (see `quantize`),
    and bounds are rounded outwards (the lower one down, the upper one up) so that they
    still hold. Without it, values and bounds are exact fractions.
    """
    values: list[Any] = [cell.value for cell in intervals]
    lower: list[Any] = [cell.lower for cell in intervals]
    upper: list[Any] = [cell.upper for cell in intervals]
    if places is not None:
        values = list(quantize(values, places))
        scale = 10**places
        lower = [None if bound is None else units(floor(bound * scale), places) for bound in lower]
        upper = [None if bound is None else units(ceil(bound * scale), places) for bound in upper]
    return {
        "meter": [cell.meter for cell in intervals],
        "start": [cell.start for cell in intervals],
        "end": [cell.end for cell in intervals],
        "value": values,
        "lower": lower,
        "upper": upper,
        "quality": [cell.quality.name.lower() for cell in intervals],
        "coverage": [float(cell.coverage) for cell in intervals],
        "causes": [",".join(sorted(cause.value for cause in cell.causes)) for cell in intervals],
    }


def _moment(value: Any) -> datetime:
    """Accept datetimes and anything that can turn itself into one (pandas Timestamp, ISO strings)."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    converter = getattr(value, "to_pydatetime", None)
    if converter is not None:
        return converter()  # type: ignore[no-any-return]
    raise TypeError(f"cannot read {value!r} as a moment in time")
