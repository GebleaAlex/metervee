"""A short tour: a rollover, a hole in the data, and a reading that arrives a day late.

Run with:  python examples/walkthrough.py
"""

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from metervee import Engine, Grid, Meter, Reading, quantize

BUCHAREST = ZoneInfo("Europe/Bucharest")
MORNING = datetime(2026, 3, 2, 8, 0, tzinfo=BUCHAREST)


def show(title: str, cells) -> None:
    print(f"\n{title}")
    print("  start   kWh     at least  at most   quality")
    values = quantize([cell.value for cell in cells], 3)
    for cell, value in zip(cells, values, strict=True):
        start = cell.start.astimezone(BUCHAREST).strftime("%H:%M")
        shown = "-" if value is None else f"{value}"
        upper = "?" if cell.upper is None else f"{float(cell.upper):g}"
        lower = "?" if cell.lower is None else f"{float(cell.lower):g}"
        print(f"  {start}   {shown:<7} {lower:<9} {upper:<9} {cell.quality.name.lower()}")
    total = sum((value for value in values if value is not None), Decimal(0))
    print(f"  total of the cells with a value: {total} kWh")


# A six-digit register that is about to wrap, on a meter that cannot do more than 40 kWh an hour.
meter = Meter.with_digits("main", 6, unit="kWh", max_rate=Decimal(40))
engine = Engine([meter])


def read(minutes: int, value: str, *, known_after: int | None = None) -> Reading:
    measured = MORNING + timedelta(minutes=minutes)
    recorded = MORNING + timedelta(minutes=minutes if known_after is None else known_after)
    return Reading("main", measured, Decimal(value), recorded, "telemetry")


engine.add(
    [
        read(0, "999981.4"),
        read(15, "999986.9"),
        read(30, "999993.1"),
        read(45, "999998.8"),
        read(60, "000004.2"),  # the register wrapped past 999999.9
        # the 09:15 and 09:30 readings never arrived
        read(105, "000019.0"),
        read(120, "000023.5"),
    ]
)

grid = Grid.parse("15min", "Europe/Bucharest")
window = (MORNING, MORNING + timedelta(hours=2))

show("What we know at 10:00", engine.intervals("main", *window, grid))

# Next day the 09:30 reading turns up in a backfill.
engine.add([read(90, "000015.6", known_after=24 * 60)])

show("After the late reading arrived", engine.intervals("main", *window, grid))
show(
    "What we would have reported at 10:00 (as_of), still reproducible",
    engine.intervals("main", *window, grid, as_of=MORNING + timedelta(hours=2)),
)
