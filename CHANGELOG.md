# Changelog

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
