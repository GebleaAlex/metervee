"""The example at the top of the README. Run with:  python examples/quickstart.py"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from metervee import Engine, Grid, Meter, Reading, quantize

start = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
# What a four-digit register showed every 15 minutes. It wraps, two readings never
# arrived, and one came through garbled.
shown = ["9998.2", "9999.1", "0000.4", None, None, "0003.1", "7341.0", "0005.0"]
readings = [
    Reading(
        "main", start + timedelta(minutes=15 * index), Decimal(value), recorded_at=start + timedelta(minutes=15 * index)
    )
    for index, value in enumerate(shown)
    if value is not None
]

engine = Engine([Meter.with_digits("main", 4, unit="kWh", max_rate=Decimal(15))])
engine.add(readings)  # any order, any number of times

cells = engine.intervals("main", start, start + timedelta(minutes=105), Grid.parse("15min"))
for cell, kwh in zip(cells, quantize([cell.value for cell in cells], 2), strict=True):
    print(
        f"{cell.start:%H:%M}  {kwh} kWh  between {float(cell.lower):g} and {float(cell.upper):g}  {cell.quality.name.lower()}"
    )
print("left out:", [str(reading.value) for reading in engine.rejected("main")])
