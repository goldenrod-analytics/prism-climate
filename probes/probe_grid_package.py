"""Probe: what is actually inside a daily PRISM grid package? (docs/requirements.md §2 table, §9)

Foundational probe. It downloads ONE daily time-series grid package and catalogs it: the
filename PRISM returns in the Content-Disposition header, the files inside the zip, the raw
contents of `.info.txt`, and the header and first rows of `.stn.csv`. It verifies the §2 daily
grid-package table and, in particular, whether `.stn.csv` carries a per-station daily value —
the fact the day-boundary probe (probe_day_boundary.py) depends on.

This is the cheapest first contact with PRISM (a single request), so it also exercises the
shared fetch helper (`_common.py`) before any heavier probe runs.

Run from the repo root with the dev environment synced. A date and element can be given on the
command line to inspect a different grid (e.g. to read the metadata off a throwaway date without
spending a download the day-boundary probe needs):

    uv run python probes/probe_grid_package.py                 # the default canonical grid
    uv run python probes/probe_grid_package.py 20240715        # a different date, same element
    uv run python probes/probe_grid_package.py 20240715 tmin   # a different date and element

It prints what it found and writes nothing on its own. Copy the summary into probes/findings.md
by hand, then fold the confirmed facts into docs/requirements.md.
"""

from __future__ import annotations

import csv
import io
import sys
import zipfile

from _common import Fetched, data_url, fetch

# A single, stable, past grid: more than six months old, so it is out of PRISM's revision window
# and will not change under us (docs/requirements.md §5). It sits inside the March DST window the
# day-boundary probe will use, so this download doubles as that probe's first real data point.
ELEMENT = "tmax"
REGION = "us"
RES = "4km"
DATE = "20250309"

# How many .stn.csv data rows to print. The file can hold thousands of stations; we only need to
# see the shape, not dump the network.
STN_ROWS_TO_SHOW = 3


def _report_verbatim(name: str, text: str) -> None:
    """Print a small text member in full. We are discovering these formats, so show them
    verbatim rather than guessing a structure. Used for `.info.txt` and the `.xml` files — the
    FGDC `.xml` may define what the `.info.txt` fields (e.g. `an91/r2112`) actually mean."""
    print(f"\n--- {name} (verbatim) ---")
    print(text.rstrip())


def _report_stn_csv(name: str, text: str) -> None:
    """Print a `.stn.csv`'s header, row count, and first few rows — the shape the day-boundary
    probe depends on, without dumping every station."""
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        print(f"\n--- {name} is empty ---")
        return
    header, *data = rows
    print(f"\n--- {name}: {len(data)} station rows ---")
    print(f"columns ({len(header)}): {header}")
    for i, row in enumerate(data[:STN_ROWS_TO_SHOW]):
        print(f"  row {i}: {row}")


def inspect(result: Fetched) -> None:
    print(f"Content-Disposition filename: {result.filename}")
    print(f"Downloaded {len(result.content):,} bytes (HTTP {result.status_code})")

    buffer = io.BytesIO(result.content)
    if not zipfile.is_zipfile(buffer):
        raise RuntimeError(
            "Response is not a zip archive — the §2 assumption (a zip, not a bare raster) is wrong."
        )

    with zipfile.ZipFile(buffer) as zf:
        names = zf.namelist()
        print("\nFiles inside the package:")
        for name in names:
            print(f"  {name}  ({zf.getinfo(name).file_size:,} bytes)")

        for name in names:
            lower = name.lower()
            if lower.endswith(".info.txt") or lower.endswith(".xml"):
                _report_verbatim(name, zf.read(name).decode("utf-8", errors="replace"))
            elif lower.endswith(".stn.csv"):
                _report_stn_csv(name, zf.read(name).decode("utf-8", errors="replace"))

        if not any(n.lower().endswith(".stn.csv") for n in names):
            print("\nNO .stn.csv in the package — the day-boundary probe design must change.")


def main() -> None:
    date = sys.argv[1] if len(sys.argv) > 1 else DATE
    element = sys.argv[2] if len(sys.argv) > 2 else ELEMENT
    url = data_url(element, date, res=RES, region=REGION)
    print(f"Fetching one daily grid package (paced, identified): {url}")
    inspect(fetch(url))
    print("\nDone. Copy the relevant facts into probes/findings.md §0.")


if __name__ == "__main__":
    main()
