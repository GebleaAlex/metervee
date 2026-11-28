# Design notes

Short records of the decisions that shape the library, and why they were made.

## 1. Readings are an append-only set

Every result is a pure function of the set of readings recorded up to a moment.

Why: the three properties that are hardest to bolt on later come for free.

* **Order independence.** A set has no order, so a late or shuffled reading cannot produce
  a different answer than the same reading arriving on time.
* **History.** Nothing is overwritten, so any past answer can be recomputed with `as_of`.
* **Idempotence.** Adding a reading twice is adding it once. Retries are safe.

Cost: a correction is a new reading and a withdrawal needs its own record (a void). Storage
grows with every correction. That is the price of being able to audit.

## 2. Conflicts are settled by the readings, never by arrival

Several readings can claim the same meter and moment. The winner is the one recorded last;
then the one from the preferred source; then a void over a value; then the larger value;
then the source name. Every step compares fields of the readings themselves, so the
ordering is total and the outcome does not depend on which one was seen first.

The last two rules are arbitrary. They exist so that there is always exactly one answer.

Whether the recording time or the source comes first is a choice the data cannot make.
"The latest reading stands" is right when a later reading is a correction. "Billing
stands" is right when one source is the reference and the others are fallbacks. The
engine takes either order (`prefer`), and both are total orders on the readings
themselves, so neither depends on arrival.

## 3. Never guess between a rollover and a reset

A register that drops from 999990 to 20 has either wrapped (30 units) or been reset
(unknown). The readings alone cannot say which.

The meter's `max_rate` can. Consumption between two readings is at most `max_rate` times
the hours between them, which rules explanations out. If exactly one explanation is left,
the step has a value. If several are left (a long gap on a small register can hide more
than one wrap), the step has bounds and no value. If none is left, the register was reset.

Without `max_rate` a decrease is reported as ambiguous. A threshold such as "treat it as a
rollover if the wrapped amount is less than half the register" would be right most of the
time and silently wrong the rest. A flag the user can act on is better than a number that
may be off by the size of the register.

The same reasoning applies to increases: over a long enough gap an increase of 50 may
really be 1050, so it is reported as ambiguous too. And on a register that wraps, with no
`max_rate` at all, an increase is only ever a lower bound: it is kept as the value, marked
`suspect`, with no upper bound. A register that wraps needs a `max_rate`.

## 3b. Readings that cannot be right

A value at or above the register's rollover point cannot have been shown by it, and is
rejected outright.

Everything else is decided by the steps that have no explanation, a spike or a reset. Each
one says that one of its two readings is wrong, or that the register really broke there.

* **A reading contradicted on both sides**, whose neighbours fit together without it, is
  rejected. One wild value looks exactly like that. Several in a row stay in, in doubt.
* **One contradiction on its own** is looked at from both sides: does the rest fit when
  the left reading is left out, and when the right one is?
    * Neither: nothing fits across. The register broke there (a reset). Nothing is touched.
    * Only one: that reading is the odd one out, and is rejected.
    * Both, or one side is the edge of the data: nothing says which is wrong. Both are
      rejected if the readings around the pair fit together, which keeps the total and
      loses its timing. Otherwise both stay in, in doubt.
* A drop to a count so low that the device could have reset and counted up to it is never
  rejected on that evidence. The readings stay in, in doubt. (`resets=False` says the
  device cannot do that.)

The steps that rest on a reading in doubt keep their value but are marked `suspect`, with
bounds from nothing to what `max_rate` allows. Steps that already have no value keep
their own bounds.

Why rejecting is safe: the register after the bad reading still counts everything, so
leaving a reading out never changes a total, only the timing between its neighbours.

This rule was rewritten twice after reviews found it wrong, and the history is worth
keeping. The first version left both readings of a contradicting pair in and flagged only
the step between them, so 1018, 1020, 1026, 1025, 1029 reported 6 as `measured` where 4
were used. The second version treated a reading as a candidate when just one of its sides
contradicted, so a single contradiction could condemn a correct reading: 0, 7, 0, 3, 7 (a
device that counted 7 and restarted) lost its 7 and its reset, and the newest reading of a
meter could discredit the one before it. The lesson is in the rule above: one
contradiction names two suspects, and only evidence from the other side of each can tell
them apart.

What it cannot do: a wrong value that lies between its neighbours looks like a right one.

## 3c. A rollover across an outage is not certain

Between two readings taken as usual, a register that drops by almost its whole range has
wrapped. Across an outage the same two readings also fit a device that was reset while
nobody was looking, and then the wrapped amount is wrong, in either direction. The
benchmark on four years of real data found exactly this: a net error of 0.82% that came
entirely from resets hidden in multi-day gaps.

So a rollover is vouched for only when the meter was being read as usual. A stretch more
than four times longer than the stretches next to it counts as an outage; a rollover
across it keeps its value but is marked `suspect`, with bounds from what the register
shows now up to what `max_rate` allows.

Why compare with the neighbours and not with a fixed duration: a meter read once a day
has no outage when a day passes. The rule needs no setting and looks only at nearby
readings.

What remains: a reset in an ordinary reading interval, on a register within a few units
of wrapping, is read as a rollover. The readings are identical in both cases. And an
ordinary increase across an outage is not doubted, although a reset followed by enough
consumption would produce it too: doubting every step after an outage would flag most
real data for a rare event.

A cost of comparing with the neighbours: the rule is not monotonic. A new, correct reading
next to a long step makes its neighbour shorter and can turn the step into an outage. More
readings usually add certainty; here they can show that there was less of it than it
seemed.

## 4. Two answers per cell: an estimate and a guarantee

When a step between two readings crosses a cell boundary, the amount is split by time.
That is an assumption (even consumption), and the cell is marked `interpolated` or
`estimated`.

The bounds make no assumption. A register that only counts up puts between nothing and all
of a crossing step into a given cell, and all of every step that lies inside it. So
`lower` and `upper` contain the truth whenever the steps they are built from do, which is
to say when the kept readings are correct, `max_rate` is a real maximum and no reset went
unseen. On a register that does not wrap, each extra reading can only move the bounds
closer together. Both properties are tested against generated ground truth.

This is why the library asks for cumulative registers first: with them the total over a
gap is exact even when its timing is unknown.

## 4b. Estimation only moves energy

A gap's total is fixed by the readings around it. An estimator's only freedom is where in
the gap that energy goes, so no estimator, however bad, can change a total or break a
bound. The profile (average rate per time of day, weekdays and weekends apart, learnt from
the meter's own measured cells up to `as_of`) is the first one. Because it is learnt from
the same set of readings, results stay a pure function of that set.

## 5. Exact arithmetic

Values enter as `Decimal` (floats are refused: `0.1` as a float is not 0.1) and are
computed as `Fraction`. Splitting 10 into three cells gives three times 10/3, which sum to
exactly 10. Rounding happens once, at the edge, with `quantize()`, which keeps the total.

Rounding never uses the caller's decimal context. A program that lowers the precision
for its own reasons must not get rounded results from here.

Cost: fractions are slower than floats. The compiled core keeps the same semantics and
buys back most of the speed (5e).

## 5b. Everything is local

Whether a reading is an outlier depends on two readings on each side. Whether a rollover
spans an outage depends on the neighbouring steps. Nothing reaches further. So the steps
that touch a window of time can be computed from the readings in it plus a fixed number
around it, and the result is the same as computing the whole history: this is a tested
property, not an approximation.

The readings a decision depends on reach three places to either side. The engine takes
ten, counted in readings that take part in the decisions: a value the register cannot
show is thrown out before any of them, and interval readings that land on one period
count as the one that stands. (A review found windows that differed from the whole
history when a device sent an error code for hours, because those readings used up the
context.) A test with adversarial data (alternating levels, adjacent bad readings) holds
the local and the whole-history answers equal.

It is what makes the engine incremental without a cache to invalidate. Adding a reading
updates a sorted index; a later query reads a slice of it. A decision rule that looked at
the whole history (a global search for the most consistent readings, a typical rate
learnt from all the data) would have broken this, which is one more reason the rules are
kept narrow.

Two things are not local. The gap profile is learnt from everything the meter measured,
so it is computed once and reused until a reading is added. And a question with `as_of`
has to work out which readings were known then, which means going through all of them.

## 5c. Interval meters have nothing to carry across a hole

A cumulative register keeps counting while nobody reads it, which is where exact totals
over gaps come from. A meter that reports the consumption of each period does not: a
missing period is simply unknown, and its cells are `missing`, not estimated. Estimating
them would mean inventing a total, which a different kind of method (and a clear label)
would have to do.

Their timestamps need slack. A reading stamped one second late would otherwise leave a
one-second hole and make its cell `missing`. With a `tolerance`, a reading close to the
end of a period is moved onto it before anything else happens. The ends of periods are
taken to be whole multiples of the period counted in UTC, which needs no setting and
depends on nothing but the reading itself, so the result stays local. Two readings that
land on the same period contradict each other: the first stands, marked `suspect`, and
the other is listed.

## 5d. Virtual meters follow the arithmetic

A virtual meter is a fixed combination of other meters, applied cell by cell. Its value
exists only where every term has one, its quality is the worst of the terms, and its
bounds are interval arithmetic: adding adds bounds, subtracting swaps them. A difference
can therefore have a negative lower bound, or none at all when the subtracted meter has
no upper bound. That is the honest answer to "how much was used that no sub-meter saw".

Interval arithmetic forgets that two terms may be the same meter: `(a + b) - a` would get
the bounds of `a` twice. So a tree of virtual meters is reduced first to one coefficient
per real meter. A meter reached by two paths is counted once, and one that cancels out
drops away, with its bounds and its quality. What is left is as tight as the arithmetic
allows, since the real meters are independent of each other.

## 5e. The compiled core is a port, and the reference decides

The Rust core reimplements three things: `reconstruct`, `allocate`, and the rounding of
cells into columns. Every rule lives in the Python code first; the port follows it and
property tests hold the two equal, with `==` and not with a tolerance, on generated
readings, meters and grids, plus fixed cases at the edges of each rule (a rollover across
a stretch exactly four times its neighbour, and just above).

Its numbers are exact rationals. They are pairs of 128-bit integers while they fit, with
checked arithmetic; the moment an intermediate result would overflow, the operation is
redone with arbitrary-precision integers. So the result is exact for any input and fast
for realistic ones. The column output uses 64-bit integers, and when a value does not fit
the engine falls back to the reference, which has no such limit.

It crosses the boundary with plain integers: times as microseconds, numbers as numerator
and denominator. That keeps the port free of time zones and of the data model. Building
one Python object per cell is what costs most, so the port can also return whole columns.

## 6. Grids follow local days, in elapsed time

Billing and reporting periods are local days, and local days are 23, 24 or 25 hours long.
A grid restarts at each local midnight and its cells are measured in elapsed time. A daily
cell is the local day itself. If a day's length is not a multiple of the step, its last
cell is shorter.

## 7. Quality is ordered

`measured < interpolated < estimated < suspect < ambiguous < missing`. A cell takes the
weakest quality of what went into it, so aggregates never look better than their parts.
`coverage` says how much of the cell is backed by steps with a known amount.
