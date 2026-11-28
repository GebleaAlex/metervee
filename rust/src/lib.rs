//! Compiled core of metervee.
//!
//! A line-for-line port of the hot paths of the Python reference implementation:
//! `reconstruct` (readings to steps), `allocate` (steps to grid cells) and `table`
//! (cells to rounded columns). It keeps the same exact arithmetic, so its results are not
//! close to the reference, they are equal to it. That equality is what the Python test
//! suite checks on generated data.
//!
//! Numbers are exact rationals (`Num`): pairs of 128-bit integers while they fit, and
//! arbitrary-precision ones from the moment they do not.
//!
//! Times are microseconds since the Unix epoch, in UTC.

mod num;
#[cfg(feature = "python")]
mod python;

pub use num::Num;

pub type Micros = i64;

const MICROS_PER_HOUR: i64 = 3_600_000_000;
/// A stretch this many times longer than the stretches next to it is an outage.
const OUTAGE_FACTOR: i64 = 4;

/// How much a value can be trusted. Larger is worse.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
#[repr(u8)]
pub enum Quality {
    Measured = 0,
    Interpolated = 1,
    Estimated = 2,
    Suspect = 3,
    Ambiguous = 4,
    Missing = 5,
}

/// Why a step got its value and quality. The numbers are bit positions in `Interval::causes`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum Cause {
    Normal = 0,
    Rollover = 1,
    AmbiguousRollover = 2,
    Decrease = 3,
    Reset = 4,
    Replacement = 5,
    Spike = 6,
    Overlap = 7,
}

/// One resolved reading: a moment and what the register showed.
#[derive(Clone, Debug)]
pub struct Reading {
    pub measured_at: Micros,
    pub value: Num,
}

/// What is known about a meter. `period` is set for interval meters and absent for cumulative ones.
#[derive(Clone, Debug)]
pub struct Meter {
    pub rollover_at: Option<Num>,
    pub max_rate: Option<Num>,
    pub multiplier: Num,
    pub replaced_at: Vec<Micros>,
    pub reject_outliers: bool,
    /// Whether the device can lose its count and start again from zero.
    pub resets: bool,
    pub period: Option<Micros>,
    /// Interval meters: how far a reading may be from the end of its period and still be moved onto it.
    pub tolerance: Micros,
}

/// Consumption between two consecutive kept readings.
#[derive(Clone, Debug, PartialEq)]
pub struct Step {
    pub start: Micros,
    pub end: Micros,
    pub delta: Option<Num>,
    pub lower: Num,
    pub upper: Option<Num>,
    pub quality: Quality,
    pub cause: Cause,
    /// Indices, in the input, of the readings left out as outliers inside this step.
    pub rejected: Vec<usize>,
}

/// Consumption in one grid cell.
#[derive(Clone, Debug, PartialEq)]
pub struct Interval {
    pub start: Micros,
    pub end: Micros,
    pub value: Option<Num>,
    pub lower: Num,
    pub upper: Option<Num>,
    pub quality: Quality,
    /// Microseconds of the cell covered by steps with a known amount.
    pub covered: Micros,
    /// One bit per `Cause` that contributed.
    pub causes: u8,
}

fn hours(start: Micros, end: Micros) -> Num {
    Num::ratio(end - start, MICROS_PER_HOUR)
}

fn make(
    start: Micros,
    end: Micros,
    delta: Option<Num>,
    lower: Num,
    upper: Option<Num>,
    quality: Quality,
    cause: Cause,
) -> Step {
    Step {
        start,
        end,
        delta,
        lower,
        upper,
        quality,
        cause,
        rejected: Vec::new(),
    }
}

/// The step between two readings of a cumulative register, judged on its own.
fn step(meter: &Meter, before: &Reading, after: &Reading) -> Step {
    let (start, end) = (before.measured_at, after.measured_at);
    let zero = Num::zero();
    // The most the meter can have recorded between the two readings.
    let limit = meter.max_rate.as_ref().map(|rate| rate * hours(start, end));

    if meter
        .replaced_at
        .iter()
        .any(|&moment| start < moment && moment <= end)
    {
        return make(
            start,
            end,
            None,
            zero,
            limit,
            Quality::Missing,
            Cause::Replacement,
        );
    }

    let raw = &after.value - &before.value;
    let went_down = raw.is_negative();
    let wrap = meter
        .rollover_at
        .as_ref()
        .map(|rollover| rollover * &meter.multiplier);

    if went_down && wrap.is_none() {
        return make(
            start,
            end,
            None,
            zero,
            limit,
            Quality::Missing,
            Cause::Reset,
        );
    }

    // The smallest consumption that explains the two readings.
    let mut base = raw * &meter.multiplier;
    if went_down {
        base += wrap.as_ref().expect("checked above");
    }

    let Some(limit) = limit else {
        if went_down {
            return make(
                start,
                end,
                None,
                zero,
                None,
                Quality::Ambiguous,
                Cause::Decrease,
            );
        }
        if wrap.is_some() {
            // Any number of whole trips around the register could hide in the increase.
            return make(
                start,
                end,
                Some(base.clone()),
                base,
                None,
                Quality::Suspect,
                Cause::Normal,
            );
        }
        return make(
            start,
            end,
            Some(base.clone()),
            base.clone(),
            Some(base),
            Quality::Measured,
            Cause::Normal,
        );
    };

    if base > limit {
        if went_down {
            return make(
                start,
                end,
                None,
                zero,
                Some(limit),
                Quality::Missing,
                Cause::Reset,
            );
        }
        // Either the reading is wrong (and the truth is below the limit) or the limit is.
        return make(
            start,
            end,
            Some(base.clone()),
            zero,
            Some(base),
            Quality::Suspect,
            Cause::Spike,
        );
    }

    // Each further trip around the register adds `wrap` and fits the readings just as well.
    if let Some(wrap) = &wrap {
        let extra_wraps = ((&limit - &base) / wrap).floor();
        if extra_wraps.is_positive() {
            let upper = &base + extra_wraps * wrap;
            return make(
                start,
                end,
                None,
                base,
                Some(upper),
                Quality::Ambiguous,
                Cause::AmbiguousRollover,
            );
        }
    }

    let cause = if went_down {
        Cause::Rollover
    } else {
        Cause::Normal
    };
    make(
        start,
        end,
        Some(base.clone()),
        base.clone(),
        Some(base),
        Quality::Measured,
        cause,
    )
}

fn unexplained(cause: Cause) -> bool {
    matches!(cause, Cause::Spike | Cause::Reset)
}

fn consistent(cause: Cause) -> bool {
    matches!(
        cause,
        Cause::Normal | Cause::Rollover | Cause::AmbiguousRollover
    )
}

/// The readings to build on, the ones left out, and the kept ones that are in doubt.
struct Split {
    /// Indices of the kept readings.
    kept: Vec<usize>,
    /// Indices of the rejected readings, in order.
    rejected: Vec<usize>,
    /// For every input reading, whether it is kept but in doubt.
    doubted: Vec<bool>,
}

/// A value the register cannot show: at or above its rollover point.
fn cannot_be_shown(meter: &Meter, reading: &Reading) -> bool {
    meter
        .rollover_at
        .as_ref()
        .is_some_and(|rollover| reading.value >= *rollover)
}

/// Whether the drop from `before` to `after` fits a device that reset to zero and has counted up to `after` since.
fn reset_fits(meter: &Meter, before: &Reading, after: &Reading, cause: Cause) -> bool {
    if !meter.resets || cause != Cause::Reset {
        return false;
    }
    let max_rate = meter
        .max_rate
        .as_ref()
        .expect("only called with a max_rate");
    &after.value * &meter.multiplier <= max_rate * hours(before.measured_at, after.measured_at)
}

/// Separate the readings to build on from the ones that cannot be right.
///
/// A reading contradicted on both sides, whose neighbours fit together without it, is rejected
/// (several in a row stay in, in doubt). A contradiction on its own is looked at from both
/// sides: if the rest fits without exactly one of its two readings, that one is rejected; if
/// it fits without either, both are rejected when the readings around the pair fit together;
/// if it fits without neither, the register broke there and nothing is touched. Whatever is
/// left unclear stays in, in doubt, and so does anything a low-count reset would explain.
fn split_outliers(meter: &Meter, readings: &[Reading]) -> Split {
    let possible: Vec<usize> = (0..readings.len())
        .filter(|&index| !cannot_be_shown(meter, &readings[index]))
        .collect();
    let mut rejected: Vec<usize> = (0..readings.len())
        .filter(|&index| cannot_be_shown(meter, &readings[index]))
        .collect();
    let mut doubted = vec![false; readings.len()];
    let count = possible.len();
    if !meter.reject_outliers || meter.max_rate.is_none() || count < 3 {
        return Split {
            kept: possible,
            rejected,
            doubted,
        };
    }

    let at = |position: usize| &readings[possible[position]];
    let causes: Vec<Cause> = (0..count - 1)
        .map(|position| step(meter, at(position), at(position + 1)).cause)
        .collect();
    // odd[k]: the step from reading k to k + 1 has no explanation
    let odd: Vec<bool> = causes.iter().map(|&cause| unexplained(cause)).collect();
    let fit = |first: usize, second: usize| consistent(step(meter, at(first), at(second)).cause);

    let mut outlier = vec![false; count];
    let mut in_doubt = vec![false; count];

    // Readings contradicted on both sides.
    let both_sides: Vec<bool> = (0..count)
        .map(|index| {
            index > 0
                && index < count - 1
                && odd[index - 1]
                && odd[index]
                && fit(index - 1, index + 1)
        })
        .collect();
    let mut index = 1;
    while index < count - 1 {
        if !both_sides[index] {
            index += 1;
            continue;
        }
        let mut last = index;
        // The final reading never qualifies, so this stops.
        while both_sides[last + 1] {
            last += 1;
        }
        if last == index {
            outlier[index] = true;
        } else {
            in_doubt[index..=last].fill(true);
        }
        index = last + 1;
    }

    // Contradictions that stand on their own.
    for left in 0..count - 1 {
        let right = left + 1;
        if !odd[left] || (left > 0 && odd[left - 1]) || (right < count - 1 && odd[right]) {
            continue;
        }
        // Some(true): the rest fits when the reading is left out. None: it sits at the edge.
        let without_left = (left > 0).then(|| fit(left - 1, right));
        let without_right = (right < count - 1).then(|| fit(left, right + 1));
        if without_left == Some(false) && without_right == Some(false) {
            continue;
        }
        let reset_fits = reset_fits(meter, at(left), at(right), causes[left]);
        if without_right == Some(false) {
            if without_left == Some(true) {
                if reset_fits {
                    in_doubt[left] = true
                } else {
                    outlier[left] = true
                }
            }
        } else if without_left == Some(false) {
            if without_right == Some(true) {
                if reset_fits {
                    in_doubt[right] = true
                } else {
                    outlier[right] = true
                }
            }
        } else if without_left == Some(true)
            && without_right == Some(true)
            && !reset_fits
            && fit(left - 1, right + 1)
        {
            outlier[left] = true;
            outlier[right] = true;
        } else {
            in_doubt[left] = true;
            in_doubt[right] = true;
        }
    }

    for position in 0..count {
        if in_doubt[position] && !outlier[position] {
            doubted[possible[position]] = true;
        }
    }
    rejected.extend(
        (0..count)
            .filter(|&position| outlier[position])
            .map(|position| possible[position]),
    );
    rejected.sort_unstable();
    let kept = (0..count)
        .filter(|&position| !outlier[position])
        .map(|position| possible[position])
        .collect();
    Split {
        kept,
        rejected,
        doubted,
    }
}

/// Turn the resolved readings of one meter (sorted, one per moment) into steps.
pub fn reconstruct(meter: &Meter, readings: &[Reading]) -> Vec<Step> {
    if let Some(period) = meter.period {
        return interval_steps(meter, readings, period);
    }
    let Split {
        kept,
        rejected,
        doubted,
    } = split_outliers(meter, readings);

    let mut steps: Vec<Step> = Vec::with_capacity(kept.len().saturating_sub(1));
    let mut skipped = 0;
    for pair in kept.windows(2) {
        let mut current = step(meter, &readings[pair[0]], &readings[pair[1]]);
        while skipped < rejected.len() && rejected[skipped] < pair[1] {
            current.rejected.push(rejected[skipped]);
            skipped += 1;
        }
        steps.push(current);
    }
    if let Some(last) = steps.last_mut() {
        // Rejected readings after the last one that was kept.
        last.rejected.extend_from_slice(&rejected[skipped..]);
    }

    // A rollover that spans an outage could be hiding a reset: keep its value, stop vouching for it.
    let lengths: Vec<Micros> = steps.iter().map(|s| s.end - s.start).collect();
    for index in 0..steps.len() {
        if steps[index].cause != Cause::Rollover {
            continue;
        }
        let before = index.checked_sub(1).map(|other| lengths[other]);
        let after = lengths.get(index + 1).copied();
        let Some(shortest) = [before, after].into_iter().flatten().min() else {
            continue;
        };
        if lengths[index] <= OUTAGE_FACTOR * shortest {
            continue;
        }
        let max_rate = meter
            .max_rate
            .as_ref()
            .expect("a rollover is only recognised with a max_rate");
        steps[index].lower = &readings[kept[index + 1]].value * &meter.multiplier;
        steps[index].upper = Some(max_rate * hours(steps[index].start, steps[index].end));
        steps[index].quality = Quality::Suspect;
    }

    // A step that rests on a reading in doubt keeps its value but is no longer vouched for.
    for index in 0..steps.len() {
        if !(doubted[kept[index]] || doubted[kept[index + 1]]) {
            continue;
        }
        let Some(delta) = steps[index].delta.clone() else {
            continue;
        };
        let max_rate = meter
            .max_rate
            .as_ref()
            .expect("readings are only doubted with a max_rate");
        let limit = max_rate * hours(steps[index].start, steps[index].end);
        steps[index].lower = Num::zero();
        steps[index].upper = Some(limit.max(delta));
        steps[index].quality = steps[index].quality.max(Quality::Suspect);
    }
    steps
}

/// Move `moment` onto the nearest whole multiple of `period` since the epoch, if it is within `tolerance`.
fn snap(moment: Micros, period: Micros, tolerance: Micros) -> Micros {
    if tolerance == 0 {
        return moment;
    }
    let nearest = (moment + period / 2).div_euclid(period) * period;
    if (nearest - moment).abs() > tolerance {
        moment
    } else {
        nearest
    }
}

/// Steps of a meter that reports the consumption of each period.
fn interval_steps(meter: &Meter, readings: &[Reading], period: Micros) -> Vec<Step> {
    let mut steps: Vec<Step> = Vec::with_capacity(readings.len());
    let mut previous: Option<Micros> = None;
    for (index, reading) in readings.iter().enumerate() {
        let end = snap(reading.measured_at, period, meter.tolerance);
        let amount = &reading.value * &meter.multiplier;
        if let Some(earlier) = previous
            && end <= earlier
        {
            // Two readings for the same period: the first one stands, and is no longer vouched for.
            let first = steps.last_mut().expect("a previous reading made a step");
            let upper = first
                .upper
                .take()
                .expect("interval steps have an upper bound");
            first.lower = Num::zero();
            first.upper = Some(upper.max(amount));
            first.quality = Quality::Suspect;
            first.cause = Cause::Overlap;
            first.rejected.push(index);
            continue;
        }
        let mut start = end - period;
        let (mut quality, mut cause, mut lower) =
            (Quality::Measured, Cause::Normal, amount.clone());
        if let Some(rate) = &meter.max_rate
            && amount > rate * hours(start, end)
        {
            (quality, cause, lower) = (Quality::Suspect, Cause::Spike, Num::zero());
        }
        if let Some(earlier) = previous
            && earlier > start
        {
            start = earlier;
            (quality, cause, lower) = (Quality::Suspect, Cause::Overlap, Num::zero());
        }
        steps.push(make(
            start,
            end,
            Some(amount.clone()),
            lower,
            Some(amount),
            quality,
            cause,
        ));
        previous = Some(end);
    }
    steps
}

/// Spread the consumption of each step evenly over the grid cells it touches.
///
/// `steps` and `cells` must be sorted and must not overlap. Steps may have holes between them.
pub fn allocate(
    steps: &[Step],
    cells: &[(Micros, Micros)],
    max_interpolation: Micros,
) -> Vec<Interval> {
    let mut intervals = Vec::with_capacity(cells.len());
    let mut first = 0;
    for &(cell_start, cell_end) in cells {
        while first < steps.len() && steps[first].end <= cell_start {
            first += 1;
        }

        let mut value = Num::zero();
        let mut known = true;
        let mut lower = Num::zero();
        let mut upper = Some(Num::zero());
        let mut quality = Quality::Measured;
        let mut causes = 0u8;
        let mut touched: i64 = 0;
        let mut covered: i64 = 0;

        let mut index = first;
        while index < steps.len() && steps[index].start < cell_end {
            let step = &steps[index];
            index += 1;
            let overlap = cell_end.min(step.end) - cell_start.max(step.start);
            let inside = step.start >= cell_start && step.end <= cell_end;
            touched += overlap;
            causes |= 1 << (step.cause as u8);
            let mut step_quality = step.quality;

            match &step.delta {
                None => known = false,
                Some(delta) => {
                    covered += overlap;
                    if inside {
                        value += delta;
                    } else {
                        let length = step.end - step.start;
                        value += delta * Num::ratio(overlap, length);
                        let assumed = if length > max_interpolation {
                            Quality::Estimated
                        } else {
                            Quality::Interpolated
                        };
                        step_quality = step_quality.max(assumed);
                    }
                }
            }

            if inside {
                lower += &step.lower;
            }
            upper = match (upper, &step.upper) {
                (Some(sum), Some(bound)) => Some(sum + bound),
                _ => None,
            };
            quality = quality.max(step_quality);
        }

        if touched < cell_end - cell_start {
            // Part of the cell is before the first reading, after the last one, or in a hole.
            known = false;
            upper = None;
            quality = Quality::Missing;
        }

        intervals.push(Interval {
            start: cell_start,
            end: cell_end,
            value: known.then_some(value),
            lower,
            upper,
            quality,
            covered,
            causes,
        });
    }
    intervals
}

/// Cells as columns of whole numbers of `10^-places` units, ready for a table.
pub struct Table {
    /// Values, rounded so that they still add up to the rounded total.
    pub value: Vec<Option<i64>>,
    /// Lower bounds, rounded down.
    pub lower: Vec<i64>,
    /// Upper bounds, rounded up.
    pub upper: Vec<Option<i64>>,
    pub quality: Vec<u8>,
    pub coverage: Vec<f64>,
    pub causes: Vec<u8>,
}

/// Round cells to `places` decimals the way `quantize` does in the reference.
///
/// Values are rounded down, then the units still owed to reach the rounded total go to the
/// values that lost the most. Returns None when a number does not fit in 64 bits, so that
/// the caller can fall back to the reference, which has no such limit.
pub fn table(intervals: &[Interval], places: u32) -> Option<Table> {
    let scale = Num::whole(10i64.checked_pow(places)?);
    let one = Num::whole(1);
    let mut value: Vec<Option<i64>> = Vec::with_capacity(intervals.len());
    let mut lost: Vec<(Num, usize)> = Vec::new();
    let mut total = Num::zero();
    let mut floors: i128 = 0;

    for (index, interval) in intervals.iter().enumerate() {
        match &interval.value {
            None => value.push(None),
            Some(exact) => {
                let scaled = exact * &scale;
                let floor = scaled.floor();
                let whole = floor.to_i64()?;
                floors += whole as i128;
                lost.push((&scaled - &floor, index));
                total += scaled;
                value.push(Some(whole));
            }
        }
    }

    let owed = i128::from(total.round_half_even().to_i64()?) - floors;
    // Largest loss first; among equals, the earlier cell.
    lost.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(&b.1)));
    for (_, index) in lost.iter().take(usize::try_from(owed).unwrap_or(0)) {
        value[*index] = Some(value[*index]?.checked_add(1)?);
    }

    let mut lower = Vec::with_capacity(intervals.len());
    let mut upper = Vec::with_capacity(intervals.len());
    for interval in intervals {
        lower.push((&interval.lower * &scale).floor().to_i64()?);
        upper.push(match &interval.upper {
            None => None,
            Some(bound) => {
                let scaled = bound * &scale;
                let floor = scaled.floor();
                Some(if floor == scaled { floor } else { floor + &one }.to_i64()?)
            }
        });
    }

    Some(Table {
        value,
        lower,
        upper,
        quality: intervals
            .iter()
            .map(|interval| interval.quality as u8)
            .collect(),
        coverage: intervals
            .iter()
            .map(|interval| interval.covered as f64 / (interval.end - interval.start) as f64)
            .collect(),
        causes: intervals.iter().map(|interval| interval.causes).collect(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const QUARTER: Micros = 15 * 60 * 1_000_000;

    fn readings(values: &[i64]) -> Vec<Reading> {
        values
            .iter()
            .enumerate()
            .map(|(index, &value)| Reading {
                measured_at: index as i64 * QUARTER,
                value: Num::whole(value),
            })
            .collect()
    }

    fn meter(digits: u32, max_rate: i64) -> Meter {
        Meter {
            rollover_at: Some(Num::whole(10i64.pow(digits))),
            max_rate: Some(Num::whole(max_rate)),
            multiplier: Num::whole(1),
            replaced_at: Vec::new(),
            reject_outliers: true,
            resets: true,
            period: None,
            tolerance: 0,
        }
    }

    fn quarters(count: i64) -> Vec<(Micros, Micros)> {
        (0..count)
            .map(|index| (index * QUARTER, (index + 1) * QUARTER))
            .collect()
    }

    #[test]
    fn a_wrapping_register_is_a_rollover() {
        let steps = reconstruct(&meter(6, 200), &readings(&[999_980, 999_990, 20, 30]));
        let deltas: Vec<Option<Num>> = steps.iter().map(|s| s.delta.clone()).collect();
        assert_eq!(
            deltas,
            vec![
                Some(Num::whole(10)),
                Some(Num::whole(30)),
                Some(Num::whole(10))
            ]
        );
        assert_eq!(steps[1].cause, Cause::Rollover);
        assert_eq!(steps[1].quality, Quality::Measured);
    }

    #[test]
    fn a_single_wild_reading_is_left_out_and_the_total_is_untouched() {
        let steps = reconstruct(&meter(6, 40), &readings(&[100, 104, 7341, 111, 115]));
        let deltas: Vec<Option<Num>> = steps.iter().map(|s| s.delta.clone()).collect();
        assert_eq!(
            deltas,
            vec![
                Some(Num::whole(4)),
                Some(Num::whole(7)),
                Some(Num::whole(4))
            ]
        );
        assert_eq!(steps[1].rejected, vec![2]);
    }

    #[test]
    fn a_step_across_cells_is_split_by_time_with_honest_bounds() {
        let input = vec![
            Reading {
                measured_at: 0,
                value: Num::whole(100),
            },
            Reading {
                measured_at: 4 * QUARTER,
                value: Num::whole(112),
            },
        ];
        let steps = reconstruct(&meter(6, 100), &input);
        for interval in allocate(&steps, &quarters(4), 2 * QUARTER) {
            assert_eq!(interval.value, Some(Num::whole(3)));
            assert_eq!(interval.lower, Num::zero());
            assert_eq!(interval.upper, Some(Num::whole(12)));
            assert_eq!(interval.quality, Quality::Estimated);
        }
    }

    #[test]
    fn a_table_rounds_so_that_the_values_still_add_up() {
        // 10 units over three quarter-hours: 3.333... each, which must come out as 3.34 + 3.33 + 3.33.
        let input = vec![
            Reading {
                measured_at: 0,
                value: Num::whole(0),
            },
            Reading {
                measured_at: 3 * QUARTER,
                value: Num::whole(10),
            },
        ];
        let steps = reconstruct(&meter(6, 100), &input);
        let cells = allocate(&steps, &quarters(4), 2 * QUARTER);
        let table = table(&cells, 2).expect("small numbers");
        assert_eq!(table.value, vec![Some(334), Some(333), Some(333), None]);
        assert_eq!(table.lower, vec![0, 0, 0, 0]);
        assert_eq!(table.upper, vec![Some(1000), Some(1000), Some(1000), None]);
        assert_eq!(table.coverage, vec![1.0, 1.0, 1.0, 0.0]);
    }
}
