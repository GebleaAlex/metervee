# Benchmark

How much of a meter's real consumption is recovered when its data is damaged in known
ways, and how much of what is reported is wrong without saying so.

```bash
python -m benchmarks.run                 # synthetic household, one year, about 15 s
python -m benchmarks.run --seed 2        # another household and other damage
python -m benchmarks.download            # fetch the UCI household data set (20 MB)
python -m benchmarks.run --uci benchmarks/data/household_power_consumption.txt   # about 1 min
python -m benchmarks.speed               # the timings quoted in the main README
```

## Method

1. **Truth.** Start from a meter's real power, minute by minute.
2. **A meter.** A register with four digits and three decimals (0000.000 to 9999.999 kWh)
   counts that energy and is read every 15 minutes. It starts where it will wrap once, a
   third of the way through.
3. **Damage** ([damage.py](damage.py)), each kind alone and then all together:
   * 5% of the readings lost, in runs: half of them 1 to 3 readings, a third 1 to 6
     hours, the rest 1 to 3 days;
   * 0.5% of the readings replaced by a random value;
   * device resets, where the register goes back to zero: about one a quarter, and at
     least one per run. The real data is 61 short runs, so there it is one every 23 days.
4. **Two pipelines** turn the readings into consumption per 15 minutes:
   * **naive** ([naive.py](naive.py)): sort, draw a straight line between consecutive
     readings, take differences, turn negative ones into zero. It is what a first
     script does. A careful script would add checks of its own, so read this row as the
     cost of having none, not as the best one can do without `metervee`;
   * **metervee**, told that the register has four digits and that the meter cannot
     exceed 15 kW (the data peaks at 11.1 kW). Once splitting gaps evenly, once with
     `gaps="profile"`.
5. **Score** against the truth. A cell is *trusted* when the pipeline gives it a value and
   does not mark it suspect (the naive pipeline trusts everything).

| Column | Meaning |
|---|---|
| Energy in trusted cells | share of the real energy that lies in cells with a trusted value |
| Net error | reported minus real energy over the trusted cells only, as a share of all the real energy |
| Cell error | sum of the absolute errors of those cells, as a share of the real energy |
| Unflagged error | the part of the cell error in cells presented as measured |
| Wrong cells shown as measured | how many cells are wrong with no warning attached |
| Bounds hold | cells with finite bounds whose `lower` and `upper` contain the real value |

A total summed over the trusted cells is short of the real total by whatever is not in
them: with 99.49% of the energy trusted, it is 0.51% short, and the flags say which cells
are the reason.

## Results

### Real household, four years

[Individual household electric power consumption](https://archive.ics.uci.edu/dataset/235)
(UCI, CC BY 4.0): one household in France, measured every minute from December 2006 to
November 2010. About 1% of its minutes have no measurement. The truth has to be complete,
so the file is cut at every missing minute and each run of a week or more is treated as a
meter of its own: 61 runs, 1,394 days, 36,484 kWh, 133,759 cells. Scores are summed over
the runs.

| Scenario | Pipeline | Energy in trusted cells | Net error | Cell error | Unflagged error | Wrong cells shown as measured | Bounds hold |
|---|---|---:|---:|---:|---:|---:|---:|
| clean, one rollover | naive | 100.00% | -0.07% | 0.07% | 0.07% | 61 of 133,759 | n/a |
| clean, one rollover | metervee | 100.00% | +0.00% | 0.00% | 0.00% | 0 of 133,759 | 100% |
| 5% of readings lost | naive | 100.00% | -0.29% | 2.86% | 2.86% | 7,062 of 133,759 | n/a |
| 5% of readings lost | metervee | 99.79% | +0.00% | 2.57% | 0.00% | 0 of 133,759 | 100% |
| 5% of readings lost | metervee, profile | 99.79% | +0.00% | 2.10% | 0.00% | 0 of 133,759 | 100% |
| 0.5% of readings garbage | naive | 100.00% | +8078.69% | 8079.84% | 8079.84% | 1,323 of 133,759 | n/a |
| 0.5% of readings garbage | metervee | 99.98% | +0.00% | 0.14% | 0.00% | 0 of 133,759 | 100% |
| device resets | naive | 100.00% | -0.10% | 0.10% | 0.10% | 100 of 133,759 | n/a |
| device resets | metervee | 99.95% | +0.01% | 0.01% | 0.01% | 1 of 133,759 | 133,758 of 133,759 |
| all of the above | naive | 100.00% | +7800.26% | 7804.74% | 7804.74% | 8,309 of 133,759 | n/a |
| all of the above | metervee | 99.49% | +0.01% | 2.55% | 0.01% | 1 of 133,759 | 133,758 of 133,759 |
| all of the above | metervee, profile | 99.49% | +0.01% | 2.13% | 0.01% | 1 of 133,759 | 133,758 of 133,759 |

Rows where the profile changes nothing are left out, here and below.

### Generated household, one year

A made-up household ([datasets.py](datasets.py)): a cycling fridge, a daily rhythm and
appliances that come on in bursts. Seed 1, 2,080 kWh, 35,040 cells.

| Scenario | Pipeline | Energy in trusted cells | Net error | Cell error | Unflagged error | Wrong cells shown as measured | Bounds hold |
|---|---|---:|---:|---:|---:|---:|---:|
| clean, one rollover | naive | 100.00% | -0.00% | 0.00% | 0.00% | 1 of 35,040 | n/a |
| clean, one rollover | metervee | 100.00% | +0.00% | 0.00% | 0.00% | 0 of 35,040 | 100% |
| 5% of readings lost | naive | 100.00% | -0.00% | 4.10% | 4.10% | 1,795 of 35,040 | n/a |
| 5% of readings lost | metervee | 100.00% | +0.00% | 4.10% | 0.00% | 0 of 35,040 | 100% |
| 5% of readings lost | metervee, profile | 100.00% | +0.00% | 3.69% | 0.00% | 0 of 35,040 | 100% |
| 0.5% of readings garbage | naive | 100.00% | +36647.56% | 36648.61% | 36648.61% | 348 of 35,040 | n/a |
| 0.5% of readings garbage | metervee | 99.96% | +0.00% | 0.21% | 0.00% | 0 of 35,040 | 100% |
| device resets | naive | 100.00% | -0.02% | 0.02% | 0.02% | 4 of 35,040 | n/a |
| device resets | metervee | 99.98% | +0.00% | 0.00% | 0.00% | 0 of 35,040 | 100% |
| all of the above | naive | 100.00% | +36305.84% | 36310.73% | 36310.73% | 2,127 of 35,040 | n/a |
| all of the above | metervee | 99.96% | +0.00% | 4.34% | 0.00% | 0 of 35,040 | 100% |
| all of the above | metervee, profile | 99.96% | +0.00% | 3.92% | 0.00% | 0 of 35,040 | 100% |

## Reading the numbers

* **Totals are exact where they are vouched for**, apart from the one cell below. A
  cumulative register keeps counting through a gap, so the energy of a gap is known even
  when its timing is not.
* **Garbage readings are the expensive mistake.** One wild value in two hundred makes the
  naive total wrong by about 80 times the real consumption. `metervee` leaves those
  readings out and loses nothing but the timing of the energy around them.
* **Even the naive pipeline's small errors are silent.** A rollover becomes a negative
  difference and is clipped to zero, once per run, with nothing to show for it.
* **One wrong cell in 133,759.** A device happened to reset when its register was within a
  few kWh of wrapping (run from 2010-01-14, cell 2010-01-17 14:45: 2.898 kWh reported as
  measured, 0.448 kWh real). A reset there produces exactly the readings a rollover
  would. No method can tell them apart from the readings alone; this is that case, found
  by running enough data. It is why the last column is a count and not a percentage.
* **Gap filling is honest more than it is clever.** Split evenly, the cell error in gaps
  is 2.57% of the energy; the profile brings it to 2.10%. All of it is flagged as an
  estimate, with bounds that hold.
* **What `metervee` declines to vouch for.** With everything wrong at once, 0.51% of the
  energy is in cells without a trusted value: rollovers that fall inside an outage (the
  benchmark makes every run wrap, which a real four-digit register does once in years)
  and the cells around resets.

## What this benchmark found

The first run on the full data set showed a net error of +0.82% in the combined scenario
that a 55-day run had not. The cause: a device reset hidden inside a multi-day gap, on a
register close to its end, read back as a rollover of the wrong size. The engine now keeps
such a value but marks it suspect, with bounds that cover a hidden reset
([design note 3c](../docs/design.md#3c-a-rollover-across-an-outage-is-not-certain)). Earlier runs led to outlier rejection and to honest
bounds for suspect jumps. This is what the benchmark is for.

A review of this benchmark then found that the "5% of readings lost" scenario was losing
10% on the real data, because gaps were added whole until the target was passed and the
runs are short. It now loses exactly 5%, and the tables above are from that version.

## Tried and not adopted

Variations of the gap profile were scored on a third of the real runs, in the "5% of
readings lost" scenario as it was before the correction above (cell error as a share of
the energy; an even split gave 5.53% on that subset and the adopted profile 4.44%):

| Variation | Cell error |
|---|---:|
| hourly or half-hourly slots instead of quarter-hours | 4.36%, 4.39% |
| no weekday and weekend distinction | 4.38% |
| a profile per day of the week | 5.15% |
| median instead of mean | 4.50% |
| scaled by the consumption just before and after the gap (1, 2, 4 hours) | 4.43% |
| the same with hourly slots | 4.35% |

None beats the adopted profile by more than a tenth of a point, and a profile per day of
the week is clearly worse, so the simplest one stays. What is left is household bursts,
which an average cannot place. The script for these runs was a throwaway and is not in
the repository, so take the table as a note of what was tried, not as a result to rely on.

## Limits of this benchmark

* One household and one kind of load. One reading interval.
* The damage is simulated. Real meters fail in ways this list does not cover.
* Each complete run is scored as a separate meter, so the profile learns from 7 to 55 days
  at a time, not from four years.
* A garbage value that happens to fall between its neighbours cannot be detected by any
  method. It did not occur in these runs; with enough data it will.
