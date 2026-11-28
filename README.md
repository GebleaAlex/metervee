# metervee

[![CI](https://github.com/GebleaAlex/metervee/actions/workflows/ci.yml/badge.svg)](https://github.com/GebleaAlex/metervee/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Consumption you can audit, from meter readings you cannot trust.

![A register that wraps, two missing readings and a garbled one, turned into consumption per quarter-hour with a quality and a range for each](docs/overview.svg)

`metervee` turns raw meter readings (electricity, water, gas, heat, any counter) into
consumption per interval. It handles what real data does: registers that wrap, meters
that reset or get replaced, wild values, duplicates, corrections, holes, and readings that
arrive a day late. Every value comes with a quality flag and with bounds, and the
library says [what those bounds assume](#what-the-guarantees-assume).

It is a pure-Python library. Its only runtime dependency is `tzdata`, and only on Windows,
where Python has no time zone database of its own. A compiled core in Rust is optional.

> **Status: early.** Version 0.2, the reference implementation. The API may change. See
> [what is not there yet](#what-is-not-there-yet).

## Quick start

```bash
pip install git+https://github.com/GebleaAlex/metervee
```

The picture above, as code ([examples/quickstart.py](examples/quickstart.py)):

```python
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
```

```text
08:00  0.90 kWh  between 0.9 and 0.9  measured
08:15  1.30 kWh  between 1.3 and 1.3  measured        <- 9999.1 to 0000.4: a rollover
08:30  0.90 kWh  between 0 and 2.7  estimated         <- two readings missing: the 2.7 kWh
08:45  0.90 kWh  between 0 and 2.7  estimated            total is exact, its timing is not
09:00  0.90 kWh  between 0 and 2.7  estimated
09:15  0.95 kWh  between 0 and 1.9  interpolated      <- 7341.0 cannot be right: left out
09:30  0.95 kWh  between 0 and 1.9  interpolated
left out: ['7341.0']
```

**Who it is for:** anyone who turns counter readings into consumption and has to stand
behind the numbers. Smart meter and sub-metering data, IoT pulse counters, energy
management and billing, ESG and carbon reporting, research on load data.

## The idea

Utilities call this job VEE: validation, estimation and editing. It is usually done inside
closed meter data management systems, or by scripts that each team writes again.
`metervee` is built on one rule that makes the hard parts fall out naturally:

**Readings are a set that only grows, and every answer is a pure function of that set.**

* The order in which readings arrive cannot matter, because a set has no order.
* Nothing is overwritten. A correction is a newer reading for the same moment, and a
  withdrawal is a *void*. So "what did we report on the 31st?" has an exact answer.
* The same readings and the same meter settings always give the same result, down to the
  last digit. All arithmetic is exact (fractions), never floating point.

## Late readings and history

A six-digit register wraps, two readings go missing, and one of them turns up the next
day ([examples/walkthrough.py](examples/walkthrough.py)):

```python
from decimal import Decimal

from metervee import Engine, Grid, Meter, Reading

meter = Meter.with_digits("main", 6, unit="kWh", max_rate=Decimal(40))
engine = Engine([meter])
engine.add(readings)  # any order, any number of times

grid = Grid.parse("15min", "Europe/Bucharest")
engine.intervals("main", start, end, grid)
engine.intervals("main", start, end, grid, as_of=yesterday_10am)
```

```text
What we know at 10:00
  start   kWh     at least  at most   quality
  08:00   5.500   5.5       5.5       measured
  08:15   6.200   6.2       6.2       measured
  08:30   5.700   5.7       5.7       measured
  08:45   5.400   5.4       5.4       measured      <- 999998.8 to 000004.2: a rollover
  09:00   4.934   0         14.8      estimated     <- two readings missing: the 14.8 kWh
  09:15   4.933   0         14.8      estimated        total is exact, its timing is not
  09:30   4.933   0         14.8      estimated
  09:45   4.500   4.5       4.5       measured
  total of the cells with a value: 42.100 kWh

After the late reading arrived
  09:00   5.700   0         11.4      interpolated
  09:15   5.700   0         11.4      interpolated
  09:30   3.400   3.4       3.4       measured
  total of the cells with a value: 42.100 kWh
```

The total never moves, and asking again with `as_of` set to 10:00 returns the first table
exactly.

## What it does

**Reconstruction.** A register that only counts up can still go down in the data. The
meter's `max_rate` (the most it can record in an hour) is the evidence that tells the
cases apart:

| The readings show | And | Result |
|---|---|---|
| an increase | it fits `max_rate` | `measured` |
| an increase | it is more than `max_rate` allows | kept, marked `suspect` |
| a decrease | one wrap of the register explains it | `measured`, cause `rollover` |
| a decrease | one wrap explains it, but across an outage | kept, marked `suspect` |
| a decrease | not even a wrap fits `max_rate`, or the register does not wrap | `missing`, cause `reset` |
| either | the gap is long enough for several wraps | `ambiguous`, with bounds |
| a decrease | the register wraps and no `max_rate` is known | `ambiguous`: it is not guessed |
| an increase | the register wraps and no `max_rate` is known | kept as a lower bound, `suspect` |

A register that wraps needs a `max_rate`. Without one, nothing says how many times it went
round.

**Readings that cannot be right.** A value the register cannot show is rejected. So is a
reading that contradicts both of its neighbours while they agree with each other. When two
readings side by side contradict each other, the readings around them decide: if the rest
fits without one of the two, that one is rejected; if it fits without either, both are
left out and the total survives, only its timing is lost; if it fits without neither, the
register really broke there and nothing is touched. In anything less clear (at the edge
of the data, or where a reset would explain it too) the readings stay in, and the steps
that rest on them are marked `suspect`. Every rejected reading is listed. A mechanical
register cannot lose its count: say so with `resets=False`, and a drop is only ever read
as a wrong reading.

**Bounds.** Splitting 12 kWh evenly over four quarter-hours is an assumption. What is
certain is that each quarter-hour got between 0 and 12. `metervee` reports both: the
estimate as `value`, the certainty as `lower` and `upper`.

**Corrections and history.** Each reading has the moment it was measured and the moment
it was recorded. A later reading for the same moment replaces the earlier one, a void
withdraws it, and `as_of` answers as if nothing recorded afterwards existed. This rests on
`recorded_at` being the time the reading reached you: stamp it on arrival.

**Gaps.** The energy of a gap is exact; only its timing has to be estimated. It is spread
evenly, or with `gaps="profile"` it follows the meter's own usual shape for that time of
day, on weekdays and at weekends.

**Two kinds of meter.** A cumulative register (each reading is the total so far), or an
interval meter (each reading is what was used in the period before it). Interval readings
are rarely stamped to the second, so a `tolerance` moves a reading that is close to the
end of a period onto it:

```python
Meter("heat", kind="interval", period=timedelta(minutes=15), tolerance=timedelta(seconds=30))
```

**Which reading stands.** When two readings claim the same moment, the one recorded last
stands. With `Engine(..., source_priority=["billing", "telemetry"], prefer="source")` the
source decides first: a billing reading stands however late a telemetry one arrives.

**Virtual meters.** Sums, differences and shares of other meters, cell by cell. A virtual
meter is only as good as its weakest term: worst quality, smallest coverage, and bounds
that follow the arithmetic (subtracting a meter swaps its bounds). A tree of virtual
meters is first reduced to the real meters it is made of, so a meter that appears on two
branches is counted once and one that cancels out does not count at all. Meters with
different units cannot be combined.

```python
VirtualMeter("floors", {"floor 1": 1, "floor 2": 1})
VirtualMeter("unmetered", {"main": 1, "floors": -1})
VirtualMeter("tenant A", {"main": "0.35"})
```

**Time.** Grids restart at local midnight and are measured in elapsed time, so the day
clocks go forward has 23 hours and 92 quarter-hours, and the day they go back has 25 and
100.

**Tables.** `readings_from_columns()` and `intervals_to_columns()` exchange plain columns
with polars, pandas or pyarrow without depending on any of them. Values are rounded so
that they still sum to the rounded total, and bounds are rounded outwards.
`engine.table()` gives the same columns in one call.

```python
readings = readings_from_columns(frame.to_dict(as_series=False), meter="main", floats="shortest")
polars.DataFrame(engine.table("main", start, end, grid, places=3))
```

## What the guarantees assume

The bounds contain the true consumption, and a `measured` value is the true one, as long as
three things hold: the readings that were kept are correct, `max_rate` really is a maximum,
and the device was not reset without it showing. `metervee` works to detect when they do
not hold, and says so with a flag. These cases it cannot detect, because the readings are
identical to innocent ones:

* **A wrong value between its neighbours.** 1020, 1023, 1025 with the middle one mistyped as
  1022.
* **A reset just before the register would have wrapped.** It looks exactly like the wrap.
  In four years of real data, with resets simulated, this happened in 1 cell of 133,759.
* **A reset hidden in a gap that leaves no drop.** If the register has climbed back above
  its old value by the next reading, nothing shows. A rollover across an outage is flagged
  for this reason; an ordinary increase across one is not.

One more thing is not monotonic: more readings usually tighten the bounds, but on a
register that wraps, a new reading can reveal that a rollover spans an outage, and that
takes certainty away.

## Speed

Adding a reading and asking about a window of time do not depend on the length of the
history, because what happens to a reading depends only on a few readings around it. The
answer for a window is tested to equal the same window computed from the whole history.

`python -m benchmarks.speed`, on a laptop, one meter read every 15 minutes:

| History | Readings | One day | All cells, reference | All cells, compiled | Columns, compiled |
|---|---:|---:|---:|---:|---:|
| 30 days | 2,706 | 2.5 ms | 0.08 s | 0.01 s | 0.01 s |
| 365 days | 32,937 | 2.5 ms | 1.03 s | 0.20 s | 0.16 s |
| 3650 days | 329,376 | 5.0 ms | 23.22 s | 3.66 s | 2.79 s |

Two kinds of question do look at the whole history: one with `as_of`, which has to work
out what was known then, and the first one with `gaps="profile"` after a reading is added.

**The compiled core** (`rust/`) is a Rust port of reconstruction, allocation and the
rounding into columns. It is optional: `pip install ./rust` builds it (it needs a Rust
toolchain), and the engine then uses it for large inputs. It keeps the arithmetic exact:
numbers are pairs of 128-bit integers while they fit and arbitrary-precision ones from the
moment they do not. Its results are equal to the Python reference, not close to it, and
the test suite checks that on generated data. `engine.table()` is where it pays most,
because no Python object is built per cell.

## Benchmark

Four years of a real household's consumption, minute by minute (the
[UCI data set](https://archive.ics.uci.edu/dataset/235), 1,394 days in 61 complete runs),
are fed through a simulated four-digit meter read every 15 minutes. Then 5% of the
readings are lost, 0.5% are replaced by random values and each run gets a device reset
(one every 23 days on average). Scored against the real consumption, per 15-minute cell:

| Pipeline | Energy in trusted cells | Net error in those cells | Wrong cells shown as measured |
|---|---:|---:|---:|
| sort, interpolate, diff, clip negatives | 100.00% | +7800.26% | 8,309 of 133,759 |
| metervee | 99.49% | +0.01% | 1 of 133,759 |

The first pipeline is deliberately the simplest one; it trusts every cell. `metervee`
declines to vouch for 0.51% of the energy (the cells around resets, and rollovers that
fall inside an outage), so a total over its trusted cells is that much short of the real
one, and says so. The one wrong cell is the reset just before a wrap described above.
Method, all scenarios, what was tried and the limits are in
[benchmarks/README.md](benchmarks/README.md).

## Tested properties

Besides ordinary tests, these are checked on generated data with
[Hypothesis](https://hypothesis.readthedocs.io):

* shuffling, batching and repeating the readings never changes any result;
* `as_of=T` equals an engine that was only ever given the readings recorded up to `T`;
* a window computed from the readings around it equals the same window computed from the
  whole history, and adding readings one at a time keeps the view right;
* the cells of a window sum to exactly the consumption between its first and last reading;
* with correct readings, the true consumption (known in the test) is inside
  `[lower, upper]` and equals `value` wherever the quality is `measured`, on registers
  that wrap and on ones that do not;
* with readings that are slightly wrong, a step that rests on two correct readings is
  never vouched for with a wrong value;
* on a register that does not wrap, adding correct readings never widens a bound or
  worsens a quality;
* a wrapping register is undone exactly when it is read often enough, and otherwise the
  truth is still inside the bounds;
* a wild value on its own is found exactly, and with correct readings none is rejected,
  including when the device resets;
* the profile moves energy inside a gap but never creates or loses any;
* a virtual meter is exactly the combination of its terms;
* the compiled core gives exactly what the Python reference gives;
* rounding never changes a total.

An independent review of the code found eight defects and several claims in this file
that a run contradicted. Each defect has a regression test in
[tests/test_review_findings.py](tests/test_review_findings.py).

```bash
pip install -e ".[dev]"
pip install ./rust          # optional: the compiled core, needs a Rust toolchain
pytest && ruff check . && mypy
python -m benchmarks.run
```

CI runs all of it on Linux and Windows, on Python 3.11 to 3.14, with and without the
compiled core.

## What is not there yet

* **Interval periods in local time.** `tolerance` assumes periods end on whole multiples
  of the period counted in UTC. That is right for quarter-hours and hours in most zones,
  and wrong for daily periods that end at local midnight.
* **Better gap estimation.** The profile cuts the error of an even split by about a fifth.
  Variations of it gained nothing more: what is left is bursts that no average can place.
  A likely range per estimated cell, tighter than the bounds, would be more useful than a
  better point estimate.
* **Storage.** Readings live in memory. There is no persistence yet.
* **A wider benchmark.** One household and one kind of load. More meters, other reading
  intervals and real damage (not simulated) are needed before the numbers say much in
  general.

## How it compares

[SaQC](https://rdm-software.pages.ufz.de/saqc/) and
[Pecos](https://github.com/sandialabs/pecos) flag suspicious values in sensor time series.
`metervee` is about the step before and after that for meters specifically: getting from
register readings to consumption, and keeping every correction reproducible.

## Design notes

The reasoning behind the main decisions is in [docs/design.md](docs/design.md).

## License

MIT
