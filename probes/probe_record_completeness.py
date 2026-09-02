"""Probe: does PRISM's daily record actually have gaps?

budget: directory listings only. No grid is downloaded, over either transport, so this spends
nothing and can be re-run freely.

`docs/requirements.md` asserted the error case for a fetch as "a future date, **or a gap in PRISM's
record**". That assertion was written at the start of the project and never checked, and a great
deal was built on top of it — the `GridUnavailable` error, the decision to collect gaps across a
range rather than abort, and a downstream consumer's plan to impute missing days.

If PRISM's record has no gaps, then "no grid for this date" is not a thing that happens to a valid,
in-range, already-published date, and a 404 means something else entirely: a date not yet published,
a request built wrong, or a problem with the file tree or the mirror. That changes what the error
should say and whether it should be permanent.

The check is cheap and direct. PRISM serves one `.zip` per date in a per-year directory, so counting
the files in a year and comparing against the days in that year answers it outright — no sampling,
no inference.
"""

from __future__ import annotations

import calendar
import re
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

MIRROR = "https://data.prism.oregonstate.edu"
USER_AGENT = "prism-climate-probe/0.0 (+https://github.com/goldenrod-analytics/prism-climate)"

# One first year, one leap year, one recent complete year, and spans in between.
YEARS = (1981, 1990, 2005, 2015, 2024, 2025)
ELEMENTS = ("tmin", "tmax", "tmean", "tdmean", "ppt", "vpdmin", "vpdmax")


def listing(element: str, year: int, res: str = "800m", region: str = "us") -> list[str] | None:
    """Every grid filename PRISM lists for one element-year, or None if there is no such year.

    A year before the record starts has no directory at all -- a 404, not an empty listing. Those
    are different answers and the caller wants to tell them apart.
    """
    url = f"{MIRROR}/time_series/{region}/an/{res}/{element}/daily/{year}/"
    try:
        with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=60) as response:
            body = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    return re.findall(r'href="(prism_[^"]+\.zip)"', body)


def missing_dates(element: str, year: int) -> list[str]:
    """Which dates in this year PRISM does not serve a grid for."""
    names = listing(element, year)
    assert names is not None, f"no directory for {element} {year}"
    served = {name.removesuffix(".zip").rsplit("_", 1)[-1] for name in names}
    days = 366 if calendar.isleap(year) else 365
    expected = []
    for month in range(1, 13):
        for day in range(1, calendar.monthrange(year, month)[1] + 1):
            expected.append(f"{year}{month:02d}{day:02d}")
    assert len(expected) == days
    return [date for date in expected if date not in served]


def main() -> int:
    print("record-completeness probe — directory listings only, no grid downloads.\n")

    gaps: dict[str, list[str]] = {}

    print("A. One element across the record")
    for year in YEARS:
        absent = missing_dates("tmax", year)
        days = 366 if calendar.isleap(year) else 365
        print(f"  tmax {year}: {days - len(absent):>3} / {days} served", end="")
        print(f"  — MISSING {absent}" if absent else "")
        if absent:
            gaps[f"tmax {year}"] = absent

    print("\nB. Every element, at the first year of record")
    for element in ELEMENTS:
        absent = missing_dates(element, 1981)
        print(f"  {element} 1981: {365 - len(absent):>3} / 365 served", end="")
        print(f"  — MISSING {absent}" if absent else "")
        if absent:
            gaps[f"{element} 1981"] = absent

    print("\nC. Before the record starts (expected: nothing)")
    before = listing("tmax", 1980)
    print(
        "  tmax 1980: no directory (404)" if before is None else f"  tmax 1980: {len(before)} files"
    )

    print("\n" + "=" * 72)
    if gaps:
        print("GAPS FOUND — the requirements assertion holds:")
        for where, dates in gaps.items():
            print(f"  {where}: {dates}")
    else:
        print("NO GAPS. Every day of every year checked is served, for every element.")
        print("A 404 on an in-range, already-published date is therefore not PRISM")
        print("lacking the grid — see findings.md.")
    return 1 if gaps else 0


if __name__ == "__main__":
    sys.exit(main())
