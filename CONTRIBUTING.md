# Contributing

Bug reports are the most useful contribution right now, above all data that the library
gets wrong. A handful of readings and what you expected is enough: see the issue template.

## Working on the code

```bash
pip install -e ".[dev]"
pip install ./rust          # optional: the compiled core, needs a Rust toolchain
pytest && ruff check . && ruff format --check . && mypy
```

CI runs these on Linux and Windows, on Python 3.11 to 3.14, and builds and tests the
compiled core on both. `python -m benchmarks.run` and `python -m benchmarks.speed` produce
the numbers quoted in the README; see [benchmarks/README.md](benchmarks/README.md) for the
run on real data.

A few rules the project is built on. A change that breaks one needs a very good reason:

* **Every answer is a function of the set of readings.** Nothing may depend on the order
  in which readings arrived.
* **Never guess.** When the readings fit two stories, say so with a flag and bounds.
* **Rules stay local.** What happens to a reading may depend on a few readings around it,
  not on the whole history. A test compares a window with the whole-history answer.
* **The Python code is the reference.** A change to `reconstruct.py` or `allocate.py` is
  ported to `rust/src/lib.rs` in the same pull request; `tests/test_compiled.py` holds the
  two equal.
* **A fix comes with a test that failed before it.** Properties on generated data where
  possible (`tests/test_properties.py`), a fixed case otherwise.

The reasoning behind the design is in [docs/design.md](docs/design.md). If a change
alters one of those decisions, change the note too.
