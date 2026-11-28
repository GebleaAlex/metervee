"""How long things take, as the history grows. The timings quoted in the README come from here.

    python -m benchmarks.speed

One six-digit meter read every 15 minutes, with three readings in fifty missing. For each
history length it times: a one-day window (which only looks at the readings around it), and
all cells of the whole history three ways: the Python reference followed by rounding into
columns, the compiled core building the same objects, and the compiled core returning the
columns directly. The three results are checked to be equal before anything is printed.

The one-day figure is the median of 25 calls. Python's garbage collector now and then
pauses for a time that grows with everything the process holds, and such a pause is not
the cost of the window.
"""

from __future__ import annotations

import statistics
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from metervee import Engine, Grid, Meter, Reading, accel, intervals_to_columns

GRID = Grid.parse("15min")
START = datetime(2025, 1, 1, tzinfo=UTC)
METER = Meter.with_digits("m", 6, max_rate=Decimal(40))


def history(days: int) -> list[Reading]:
    readings = []
    for index in range(days * 96):
        if index % 50 in (7, 8, 9):
            continue
        moment = START + timedelta(minutes=15 * index)
        readings.append(Reading("m", moment, (Decimal(index * 37) / 10) % 1_000_000, moment, "speed"))
    return readings


def main() -> None:
    print("| History | Readings | One day | All cells, reference | All cells, compiled | Columns, compiled |")
    print("|---|---:|---:|---:|---:|---:|")
    for days in (30, 365, 3650):
        readings = history(days)
        end = START + timedelta(days=days)
        middle = START + timedelta(days=days // 2)
        reference = Engine([METER], core="python")
        reference.add(readings)

        calls = []
        for _ in range(25):
            started = time.perf_counter()
            reference.intervals("m", middle, middle + timedelta(days=1), GRID)
            calls.append(time.perf_counter() - started)

        started = time.perf_counter()
        cells = reference.intervals("m", START, end, GRID)
        columns = intervals_to_columns(cells, places=3)
        whole = time.perf_counter() - started
        row = [f"{days} days", f"{len(readings):,}", f"{statistics.median(calls) * 1000:.1f} ms", f"{whole:.2f} s"]

        if accel.available():
            compiled = Engine([METER], core="compiled")
            compiled.add(readings)
            started = time.perf_counter()
            fast_cells = compiled.intervals("m", START, end, GRID)
            objects = time.perf_counter() - started
            started = time.perf_counter()
            fast_columns = compiled.table("m", START, end, GRID, places=3)
            direct = time.perf_counter() - started
            assert fast_cells == cells and fast_columns == columns
            row += [f"{objects:.2f} s", f"{direct:.2f} s"]
        else:
            row += ["not installed", "not installed"]
        print("| " + " | ".join(row) + " |")


if __name__ == "__main__":
    main()
