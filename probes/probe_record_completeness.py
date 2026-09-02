"""Probe: does PRISM's daily record have gaps?

budget: directory listings only. No grid is downloaded, over either transport, so this spends
nothing against the web service's download budget. Paced anyway — PRISM blocks by IP address, and a
few hundred listings in a burst is not how to be a good guest.

`docs/requirements.md` asserted the error case for a fetch as "a future date, **or a gap in PRISM's
record**". That assertion was written at the start of the project and never checked, and a great
deal was built on top of it — the `GridUnavailable` error, the decision to collect absences across a
range rather than abort, and a downstream consumer's plan to impute missing days.

If PRISM's record has no gaps, then "no grid for this date" is not a thing that happens to a valid,
in-range, already-published date, and a 404 means something else entirely: a date not yet published,
a request built wrong, or a problem with the file tree or the mirror. That changes what the error
should say and whether it should be permanent.

The check is cheap and direct, and it does not sample. PRISM serves one `.zip` per date in a
per-year directory, so enumerating a year's listing and differencing it against the calendar answers
it outright, one year at a time.

Two sweeps:

  A. **One element, the whole record.** Every year from 1981 to the last complete one, for ``tmax``.
     This is the strong claim — not "we looked at some years" but "every day of the record".

  B. **Every element, several years.** The same check for all seven time-series variables at points
     spread across the record, so the result is not a property of ``tmax`` alone.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

MIRROR = "https://data.prism.oregonstate.edu"
USER_AGENT = "prism-climate-probe/0.0 (+https://github.com/goldenrod-analytics/prism-climate)"

#: PRISM's daily record starts here (requirements §2).
FIRST_YEAR = 1981
#: Years checked for every element in sweep B — spread across the record, including a leap year.
ELEMENT_YEARS = (1981, 1995, 2005, 2015, 2024)
ELEMENTS = ("tmin", "tmax", "tmean", "tdmean", "ppt", "vpdmin", "vpdmax")

#: Seconds between requests. Listings are small, but PRISM blocks by IP and we are a guest.
PACE = 0.4

_last: float | None = None


def _pace() -> None:
    global _last
    if _last is not None:
        wait = PACE - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
    _last = time.monotonic()


def listing(element: str, year: int, res: str = "800m", region: str = "us") -> list[str] | None:
    """Every grid filename PRISM lists for one element-year, or None if there is no such year.

    A year before the record starts has no directory at all — a 404, not an empty listing. Those
    are different answers and the caller wants to tell them apart.
    """
    _pace()
    url = f"{MIRROR}/time_series/{region}/an/{res}/{element}/daily/{year}/"
    try:
        with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=60) as response:
            body = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    return re.findall(r'href="(prism_[^"]+\.zip)"', body)


def dates_in(year: int) -> list[str]:
    """Every calendar date in a year, as PRISM date tokens."""
    return [
        f"{year}{month:02d}{day:02d}"
        for month in range(1, 13)
        for day in range(1, calendar.monthrange(year, month)[1] + 1)
    ]


def missing_dates(element: str, year: int) -> list[str]:
    """Which dates in this year PRISM does not serve a grid for."""
    names = listing(element, year)
    assert names is not None, f"no directory for {element} {year}"
    served = {name.removesuffix(".zip").rsplit("_", 1)[-1] for name in names}
    return [date for date in dates_in(year) if date not in served]


def report(label: str, element: str, year: int, gaps: dict[str, list[str]]) -> None:
    absent = missing_dates(element, year)
    days = len(dates_in(year))
    print(f"  {label:<16} {days - len(absent):>3} / {days} served", end="")
    print(f"   MISSING {absent}" if absent else "")
    if absent:
        gaps[label] = absent


def main() -> int:
    last_complete = dt.date.today().year - 1
    years = list(range(FIRST_YEAR, last_complete + 1))
    total = len(years) + len(ELEMENTS) * len(ELEMENT_YEARS) + 1

    print("record-completeness probe — directory listings only, no grid downloads.")
    print(f"{total} listings, paced {PACE}s apart.\n")

    gaps: dict[str, list[str]] = {}

    print(f"A. tmax, every year of the record ({FIRST_YEAR}-{last_complete})")
    for year in years:
        report(f"tmax {year}", "tmax", year, gaps)

    print(f"\nB. Every element, at {', '.join(str(y) for y in ELEMENT_YEARS)}")
    for element in ELEMENTS:
        for year in ELEMENT_YEARS:
            report(f"{element} {year}", element, year, gaps)

    print("\nC. Before the record starts (expected: no directory)")
    before = listing("tmax", FIRST_YEAR - 1)
    print(
        f"  tmax {FIRST_YEAR - 1}: no directory (404)"
        if before is None
        else f"  tmax {FIRST_YEAR - 1}: {len(before)} files"
    )

    print("\n" + "=" * 72)
    if gaps:
        print("GAPS FOUND — the requirements assertion holds:")
        for where, dates in gaps.items():
            print(f"  {where}: {dates}")
        return 1

    checked = sum(len(dates_in(y)) for y in years)
    checked += sum(len(dates_in(y)) * len(ELEMENTS) for y in ELEMENT_YEARS)
    print(f"NO GAPS. {checked:,} element-days checked, every one served.")
    print("A 404 on an in-range, already-published date is therefore not PRISM")
    print("lacking the grid — see findings.md §7.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
