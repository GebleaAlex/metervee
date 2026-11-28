//! The Python module `metervee_core`.
//!
//! Numbers cross the boundary as (numerator, denominator) pairs of Python ints, so nothing
//! is rounded on the way in or out. Times are microseconds since the Unix epoch.

use num_bigint::BigInt;
use num_traits::Zero;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::{Interval, Meter, Micros, Num, Reading, Step};

type Pair = (BigInt, BigInt);
type StepRow = (
    Micros,
    Micros,
    Option<Pair>,
    Pair,
    Option<Pair>,
    u8,
    u8,
    Vec<usize>,
);
type IntervalRow = (Option<Pair>, Pair, Option<Pair>, u8, Micros, u8);
type Columns = (
    Vec<Option<i64>>,
    Vec<i64>,
    Vec<Option<i64>>,
    Vec<u8>,
    Vec<f64>,
    Vec<u8>,
);

fn number(pair: Pair) -> Num {
    Num::from_big(pair.0, pair.1)
}

/// A number arriving from Python: read as two 128-bit integers when it fits, which needs
/// no allocation, and as arbitrary-precision integers otherwise.
#[derive(FromPyObject)]
enum Incoming {
    Small(i128, i128),
    Big(BigInt, BigInt),
}

impl From<Incoming> for Num {
    fn from(incoming: Incoming) -> Num {
        match incoming {
            Incoming::Small(numerator, denominator) => Num::from_i128(numerator, denominator),
            Incoming::Big(numerator, denominator) => Num::from_big(numerator, denominator),
        }
    }
}

/// The settings of a meter, as they arrive from Python.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Settings {
    rollover_at: Option<Pair>,
    max_rate: Option<Pair>,
    multiplier: Pair,
    replaced_at: Vec<Micros>,
    reject_outliers: bool,
    resets: bool,
    period: Option<Micros>,
    tolerance: Micros,
}

impl From<Settings> for Meter {
    fn from(settings: Settings) -> Meter {
        Meter {
            rollover_at: settings.rollover_at.map(number),
            max_rate: settings.max_rate.map(number),
            multiplier: number(settings.multiplier),
            replaced_at: settings.replaced_at,
            reject_outliers: settings.reject_outliers,
            resets: settings.resets,
            period: settings.period,
            tolerance: settings.tolerance,
        }
    }
}

impl Incoming {
    fn has_zero_denominator(&self) -> bool {
        match self {
            Incoming::Small(_, denominator) => *denominator == 0,
            Incoming::Big(_, denominator) => denominator.is_zero(),
        }
    }
}

/// The readings, or an error for input the engine itself would never send.
fn readings(times: Vec<Micros>, values: Vec<Incoming>) -> PyResult<Vec<Reading>> {
    if times.len() != values.len() {
        return Err(PyValueError::new_err(
            "times and values must have the same length",
        ));
    }
    if values.iter().any(Incoming::has_zero_denominator) {
        return Err(PyValueError::new_err("a value has a zero denominator"));
    }
    Ok(times
        .into_iter()
        .zip(values)
        .map(|(measured_at, value)| Reading {
            measured_at,
            value: value.into(),
        })
        .collect())
}

fn step_row(step: &Step) -> StepRow {
    (
        step.start,
        step.end,
        step.delta.as_ref().map(Num::to_pair),
        step.lower.to_pair(),
        step.upper.as_ref().map(Num::to_pair),
        step.quality as u8,
        step.cause as u8,
        step.rejected.clone(),
    )
}

fn interval_row(interval: &Interval) -> IntervalRow {
    (
        interval.value.as_ref().map(Num::to_pair),
        interval.lower.to_pair(),
        interval.upper.as_ref().map(Num::to_pair),
        interval.quality as u8,
        interval.covered,
        interval.causes,
    )
}

/// Steps between the readings of one meter.
#[pyfunction]
fn reconstruct(
    py: Python<'_>,
    times: Vec<Micros>,
    values: Vec<Incoming>,
    settings: Settings,
) -> PyResult<Vec<StepRow>> {
    let meter = Meter::from(settings);
    let readings = readings(times, values)?;
    Ok(py.detach(|| {
        crate::reconstruct(&meter, &readings)
            .iter()
            .map(step_row)
            .collect()
    }))
}

/// Steps, and the grid cells they fill, in one call.
#[pyfunction]
fn intervals(
    py: Python<'_>,
    times: Vec<Micros>,
    values: Vec<Incoming>,
    cells: Vec<(Micros, Micros)>,
    max_interpolation: Micros,
    settings: Settings,
) -> PyResult<Vec<IntervalRow>> {
    let meter = Meter::from(settings);
    let readings = readings(times, values)?;
    Ok(py.detach(|| {
        let steps = crate::reconstruct(&meter, &readings);
        crate::allocate(&steps, &cells, max_interpolation)
            .iter()
            .map(interval_row)
            .collect()
    }))
}

/// Grid cells as columns of whole numbers of `10^-places` units, or None if a number is too large for that.
#[pyfunction]
fn table(
    py: Python<'_>,
    times: Vec<Micros>,
    values: Vec<Incoming>,
    cells: Vec<(Micros, Micros)>,
    max_interpolation: Micros,
    places: u32,
    settings: Settings,
) -> PyResult<Option<Columns>> {
    let meter = Meter::from(settings);
    let readings = readings(times, values)?;
    Ok(py.detach(|| {
        let steps = crate::reconstruct(&meter, &readings);
        let cells = crate::allocate(&steps, &cells, max_interpolation);
        let table = crate::table(&cells, places)?;
        Some((
            table.value,
            table.lower,
            table.upper,
            table.quality,
            table.coverage,
            table.causes,
        ))
    }))
}

#[pymodule]
fn metervee_core(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(reconstruct, module)?)?;
    module.add_function(wrap_pyfunction!(intervals, module)?)?;
    module.add_function(wrap_pyfunction!(table, module)?)?;
    module.add("__version__", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}
