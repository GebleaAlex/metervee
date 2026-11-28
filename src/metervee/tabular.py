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

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from math import ceil, floor
from typing import Any, Literal
from zoneinfo import ZoneInfo

from .exact import quantize, units
from .model import Interval, Reading


def readings_from_columns(
    columns: Mapping[str, Sequence[Any]],
    *,
    meter: str | None = None,
    source: str = "",
    floats: Literal["refuse", "shortest"] = "refuse",
    names: Mapping[str, str] | None = None,
    tz: str | None = None,
    blank: Literal["void", "skip"] = "void",
) -> list[Reading]:
    """Build readings from columns named `measured_at`, `value` and optionally `meter`, `recorded_at`, `source`.

    `names` maps those names to the ones your data uses, for example
    `{"measured_at": "timestamp", "value": "reading"}`. `tz` is the zone that timestamps
    without one are in (without it they are refused). `blank` says what a missing value
    means: a void that withdraws an earlier reading, or a row to skip.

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
    if blank not in ("void", "skip"):
        raise ValueError(f"blank must be 'void' or 'skip', not {blank!r}")
    if names:
        renamed = {theirs: ours for ours, theirs in names.items()}
        columns = {renamed.get(name, name): column for name, column in columns.items()}
    zone = None if tz is None else ZoneInfo(tz)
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
        if (isinstance(value, float) and value != value) or value == "":
            value = None  # NaN is how float columns say "missing", an empty string how CSV does
        if value is None and blank == "skip":
            continue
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
                _moment(measured[row], zone, row),
                value,
                _moment(columns["recorded_at" if "recorded_at" in columns else "measured_at"][row], zone, row),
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


def readings_from_rows(rows: Iterable[Mapping[str, Any]], **options: Any) -> list[Reading]:
    """Build readings from rows, such as `csv.DictReader` yields. Takes the options of `readings_from_columns`.

        with open("readings.csv", newline="") as file:
            readings = readings_from_rows(
                csv.DictReader(file),
                names={"measured_at": "timestamp", "value": "reading"},
                meter="main", tz="Europe/Bucharest", blank="skip",
            )

    Values read from text are exact: "0.1" is 0.1.
    """
    rows = list(rows)
    columns: dict[str, list[Any]] = {}
    for name in {name for row in rows for name in row}:
        columns[name] = [row.get(name) for row in rows]
    return readings_from_columns(columns, **options)


def intervals_to_rows(
    intervals: Sequence[Interval], *, places: int | None = None, tz: str | None = None
) -> list[dict[str, Any]]:
    """One dict per interval, with the columns of `intervals_to_columns`. `tz` gives the zone for start and end."""
    columns = intervals_to_columns(intervals, places=places)
    if tz is not None:
        zone = ZoneInfo(tz)
        columns["start"] = [moment.astimezone(zone) for moment in columns["start"]]
        columns["end"] = [moment.astimezone(zone) for moment in columns["end"]]
    return [dict(zip(columns, row, strict=True)) for row in zip(*columns.values(), strict=True)]


def _moment(value: Any, zone: ZoneInfo | None = None, row: int | None = None) -> datetime:
    """Accept datetimes and anything that can turn itself into one (pandas Timestamp, ISO strings)."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    elif not isinstance(value, datetime):
        converter = getattr(value, "to_pydatetime", None)
        if converter is None:
            raise TypeError(f"cannot read {value!r} as a moment in time")
        value = converter()
    if value.tzinfo is None:
        if zone is None:
            where = "" if row is None else f"row {row}: "
            raise ValueError(f"{where}{value.isoformat()} has no time zone; pass tz=... to say which zone it is in")
        value = value.replace(tzinfo=zone)
    return value  # type: ignore[no-any-return]
