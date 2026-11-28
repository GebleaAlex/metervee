"""The benchmark is evidence, so its own machinery is tested too."""

import random
from datetime import UTC, datetime
from fractions import Fraction

import pytest

from benchmarks.damage import WRAP_WH, Raw, corrupt_values, drop_gaps, read_register, true_cumulative_wh
from benchmarks.datasets import Dataset, synthetic_household, uci_household
from benchmarks.naive import naive_cells
from benchmarks.run import run


def test_the_synthetic_household_is_reproducible_and_plausible():
    first, again = synthetic_household(seed=3, days=7), synthetic_household(seed=3, days=7)
    assert first == again
    assert first != synthetic_household(seed=4, days=7)
    daily_kwh = sum(first.watts) / 60 / 1000 / 7
    assert 3 < daily_kwh < 30
    assert max(first.watts) < 15_000


def test_the_register_wraps_and_resets():
    dataset = Dataset("flat", datetime(2025, 1, 1, tzinfo=UTC), (6000,) * 60)  # 6 kW: 100 Wh a minute
    cumulative = true_cumulative_wh(dataset)
    assert cumulative[-1] == 6000
    wrapped = read_register(cumulative, first=0, every=15, start_at_wh=WRAP_WH - 2000)
    assert [raw.shown_wh for raw in wrapped] == [WRAP_WH - 2000, WRAP_WH - 500, 1000, 2500, 4000]
    reset = read_register(cumulative, first=0, every=15, start_at_wh=50_000, resets=[20])
    assert [raw.shown_wh for raw in reset] == [50_000, 51_500, 1000, 2500, 4000]


def test_damage_is_reproducible_and_of_the_requested_size():
    raws = [Raw(15 * index, 10 * index) for index in range(2000)]
    kept = drop_gaps(raws, random.Random(5), 0.05)
    assert kept == drop_gaps(raws, random.Random(5), 0.05)
    assert kept[0] == raws[0] and kept[-1] == raws[-1]
    assert len(raws) - len(kept) == 100  # exactly the 5% that was asked for
    damaged = corrupt_values(raws, random.Random(5), 0.01)
    assert sum(a != b for a, b in zip(raws, damaged, strict=True)) == 20


def test_the_naive_pipeline_is_exact_on_clean_data_and_clips_a_rollover():
    raws = [Raw(0, 100), Raw(15, 130), Raw(45, 190), Raw(60, 5)]
    assert naive_cells(raws, [0, 15, 30, 45, 60, 75]) == [30, 30, 30, 0, None]
    assert naive_cells(raws, [0, 30]) == [Fraction(60)]


def test_the_uci_file_is_cut_into_its_complete_runs(tmp_path):
    path = tmp_path / "household_power_consumption.txt"
    path.write_text(
        "Date;Time;Global_active_power;Global_reactive_power;Voltage;Global_intensity;"
        "Sub_metering_1;Sub_metering_2;Sub_metering_3\n"
        "16/12/2006;17:24:00;4.216;0.418;234.840;18.400;0.000;1.000;17.000\n"
        "16/12/2006;17:25:00;?;?;?;?;?;?;\n"
        "16/12/2006;17:26:00;5.374;0.498;233.290;23.000;0.000;2.000;17.000\n"
        "16/12/2006;17:27:00;0.3;0.502;233.740;23.000;0.000;1.000;17.000\n"
        "16/12/2006;17:29:00;3.666;0.528;235.680;15.800;0.000;1.000;17.000\n",
        encoding="ascii",
    )
    first, second, third = uci_household(path, min_days=0)
    assert (first.start, first.watts) == (datetime(2006, 12, 16, 17, 24, tzinfo=UTC), (4216,))
    assert (second.start, second.watts) == (datetime(2006, 12, 16, 17, 26, tzinfo=UTC), (5374, 300))
    assert third.watts == (3666,)
    with pytest.raises(ValueError, match="no run of 7 complete days"):
        uci_household(path)


def test_on_clean_data_metervee_is_exact_and_the_naive_pipeline_loses_the_rollover():
    results = run([synthetic_household(seed=2, days=30), synthetic_household(seed=5, days=20)], seed=2)
    clean = results["clean, one rollover"]
    assert clean["metervee"].cells == 50 * 96
    assert clean["metervee"].share("reported_wh") == 1
    assert clean["metervee"].absolute_wh == 0
    assert clean["metervee"].bounds_hold == 1
    assert clean["naive"].unflagged_wrong == 2 and clean["naive"].net_wh < 0  # one rollover in each run
    for scenario in results.values():
        assert scenario["metervee"].unflagged_wrong == 0
