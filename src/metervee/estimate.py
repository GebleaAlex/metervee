"""A meter's usual shape of consumption, used to place energy inside long gaps."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from fractions import Fraction
from zoneinfo import ZoneInfo

from .grid import Grid
from .model import Interval, Step

_MICROSECOND = timedelta(microseconds=1)
_Slot = tuple[bool, int]


class Profile:
    """Typical consumption for each time of day, on weekdays and at weekends.

    It is learnt from the meter's own measured cells: for every slot (say, weekdays at
    18:15) the average rate over all measured cells that fall in it. A slot that was never
    measured takes the meter's overall average.

    The profile only decides *where* in a gap the energy goes. How much energy the gap
    holds is known exactly from the readings on either side, and is not changed.
    """

    def __init__(self, grid: Grid, measured: Iterable[Interval]) -> None:
        self._grid = grid
        self._zone = ZoneInfo(grid.tz)
        energy: dict[_Slot, Fraction] = {}
        duration: dict[_Slot, int] = {}
        for cell in measured:
            if cell.value is None:
                continue
            slot = self._slot(cell.start)
            energy[slot] = energy.get(slot, Fraction(0)) + cell.value
            duration[slot] = duration.get(slot, 0) + (cell.end - cell.start) // _MICROSECOND
        self._rates = {slot: energy[slot] / duration[slot] for slot in energy}
        total = sum(duration.values())
        self._fallback = sum(energy.values(), Fraction(0)) / total if total else Fraction(0)
        self._totals: dict[tuple[datetime, datetime], Fraction] = {}

    def share(self, step: Step, cell_start: datetime, overlap: int) -> Fraction | None:
        """The share of `step`'s energy expected in `overlap` microseconds of the cell at `cell_start`.

        None when the profile has nothing to say (it expects no consumption anywhere in
        the step), in which case the caller splits by time.
        """
        total = self._expected(step)
        if not total:
            return None
        return self._rate(cell_start) * overlap / total

    def _expected(self, step: Step) -> Fraction:
        key = (step.start, step.end)
        if key not in self._totals:
            total = Fraction(0)
            # Start early enough to include the cell that is already running at step.start.
            for cell_start, cell_end in self._grid.cells(step.start - timedelta(hours=26), step.end):
                overlap = (min(cell_end, step.end) - max(cell_start, step.start)) // _MICROSECOND
                if overlap > 0:
                    total += self._rate(cell_start) * overlap
            self._totals[key] = total
        return self._totals[key]

    def _rate(self, cell_start: datetime) -> Fraction:
        return self._rates.get(self._slot(cell_start), self._fallback)

    def _slot(self, cell_start: datetime) -> _Slot:
        local = cell_start.astimezone(self._zone)
        return (local.weekday() >= 5, local.hour * 60 + local.minute)
