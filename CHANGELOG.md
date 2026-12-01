# Changelog

## 0.3.0

First version on PyPI.

* Contradicting readings are decided from both sides: one contradiction no longer condemns
  a correct reading, at a low-count reset or at the edge of the data.
* `Meter(resets=False)` for mechanical registers.
* `engine.total()` and `engine.totals()` for any range, with `month_edges()` for calendar
  months; `engine.explain()`; `engine.steps()` and `engine.rejected()` for a window.
* `readings_from_rows()` and `intervals_to_rows()`, with column names, a zone for
  timestamps without one, and blank values as rows to skip.
* `Reading.recorded_at` is optional. A grid can be given as text, such as `"15min"`.
* A window now equals the whole history also next to runs of readings the register cannot
  show, and next to many interval readings for one period.

## 0.2.0

First public version.

* Cumulative registers: rollovers, resets, replaced devices, readings that cannot be right.
* Interval meters, with a tolerance for timestamps that are a little off.
* Quality flags and guaranteed bounds on every value.
* Corrections, voids and `as_of`: any past answer can be reproduced.
* Gap filling: even, or by the meter's own usual profile.
* Virtual meters: sums, differences and shares, reduced to the real meters behind them.
* Local computation: a window of time costs the same however long the history is.
* Optional compiled core in Rust, equal to the Python reference.
* Benchmark on four years of real household data, with the method and its limits.
