"""Draw docs/overview.svg, the picture at the top of the README, from the quickstart data.

python docs/make_overview.py
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from metervee import Engine, Grid, Meter, Quality, Reading

START = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
SHOWN = ["9998.2", "9999.1", "0000.4", None, None, "0003.1", "7341.0", "0005.0"]
COLOURS = {Quality.MEASURED: "#0ea5e9", Quality.INTERPOLATED: "#a78bfa", Quality.ESTIMATED: "#f59e0b"}
INK, FAINT, BAD = "#64748b", "#94a3b8", "#ef4444"
WIDTH, LEFT, CELL = 780, 70, 92


def main() -> None:
    readings = [
        Reading("main", START + timedelta(minutes=15 * index), Decimal(value), START)
        for index, value in enumerate(SHOWN)
        if value is not None
    ]
    engine = Engine([Meter.with_digits("main", 4, max_rate=Decimal(15))])
    engine.add(readings)
    cells = engine.intervals("main", START, START + timedelta(minutes=105), Grid.parse("15min"))
    rejected = {reading.measured_at for reading in engine.rejected("main")}

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} 400" font-family="ui-sans-serif, system-ui, sans-serif" font-size="13">',
        f'<text x="{LEFT}" y="24" fill="{INK}" font-weight="600">What the register showed</text>',
    ]
    # the readings, as the values the register displayed
    for index, value in enumerate(SHOWN):
        x = LEFT + index * CELL
        moment = START + timedelta(minutes=15 * index)
        out.append(f'<text x="{x}" y="108" fill="{FAINT}" text-anchor="middle" font-size="11">{moment:%H:%M}</text>')
        if value is None:
            out.append(f'<circle cx="{x}" cy="64" r="6" fill="none" stroke="{FAINT}" stroke-dasharray="3 3"/>')
            out.append(f'<text x="{x}" y="88" fill="{FAINT}" text-anchor="middle">missing</text>')
            continue
        wrong = moment in rejected
        colour = BAD if wrong else INK
        out.append(f'<circle cx="{x}" cy="64" r="6" fill="{colour}"/>')
        style = ' text-decoration="line-through"' if wrong else ""
        out.append(f'<text x="{x}" y="88" fill="{colour}" text-anchor="middle"{style}>{value}</text>')
        if wrong:
            out.append(
                f'<text x="{x}" y="46" fill="{BAD}" text-anchor="middle" font-size="11">garbled: left out</text>'
            )
    out.append(
        f'<text x="{LEFT + 1.5 * CELL}" y="46" fill="{INK}" text-anchor="middle" font-size="11">wraps past 9999.9</text>'
    )

    # the consumption per cell, with what is certain about it
    base, scale = 340, 60  # y of zero, pixels per kWh
    out.append(
        f'<text x="{LEFT}" y="150" fill="{INK}" font-weight="600">What metervee reports (kWh per 15 minutes)</text>'
    )
    out.append(f'<line x1="{LEFT - 20}" y1="{base}" x2="{LEFT + 7 * CELL + 20}" y2="{base}" stroke="{FAINT}"/>')
    for index, cell in enumerate(cells):
        assert cell.value is not None and cell.lower is not None and cell.upper is not None
        x = LEFT + index * CELL + CELL / 2
        height = float(cell.value) * scale
        colour = COLOURS[cell.quality]
        out.append(
            f'<rect x="{x - 26}" y="{base - height:.1f}" width="52" height="{height:.1f}" rx="3" fill="{colour}"/>'
        )
        if cell.lower != cell.upper:
            top, bottom = base - float(cell.upper) * scale, base - float(cell.lower) * scale
            out.append(f'<line x1="{x}" y1="{top:.1f}" x2="{x}" y2="{bottom:.1f}" stroke="{INK}" stroke-width="1.5"/>')
            out.append(
                f'<line x1="{x - 7}" y1="{top:.1f}" x2="{x + 7}" y2="{top:.1f}" stroke="{INK}" stroke-width="1.5"/>'
            )
        out.append(f'<text x="{x}" y="{base + 18}" fill="{INK}" text-anchor="middle">{float(cell.value):.2f}</text>')
        out.append(
            f'<text x="{x}" y="{base + 36}" fill="{colour}" text-anchor="middle" font-size="11">{cell.quality.name.lower()}</text>'
        )
    out.append(
        f'<text x="{LEFT + 7 * CELL}" y="150" fill="{FAINT}" text-anchor="end" font-size="11">'
        "the line is the range the true value is certain to be in</text>"
    )
    out.append("</svg>")
    target = Path(__file__).parent / "overview.svg"
    target.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"wrote {target}")


if __name__ == "__main__":
    main()
