"""Fetch the public data set the benchmark can run on.

    python -m benchmarks.download

Individual household electric power consumption, UCI Machine Learning Repository,
https://archive.ics.uci.edu/dataset/235 (CC BY 4.0). About 20 MB to download, 130 MB
unpacked into benchmarks/data/, which git ignores.
"""

from __future__ import annotations

import io
import urllib.request
import zipfile
from pathlib import Path

URL = "https://archive.ics.uci.edu/static/public/235/individual+household+electric+power+consumption.zip"
TARGET = Path(__file__).parent / "data"


def main() -> None:
    TARGET.mkdir(exist_ok=True)
    print(f"Downloading {URL}")
    with urllib.request.urlopen(URL) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))
    archive.extract("household_power_consumption.txt", TARGET)
    print(f"Saved {TARGET / 'household_power_consumption.txt'}")
    print("Run:  python -m benchmarks.run --uci benchmarks/data/household_power_consumption.txt")


if __name__ == "__main__":
    main()
