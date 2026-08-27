"""Probe: the releaseDate service, and the provisional/stable threshold it reveals.
(docs/requirements.md §2 version signals, §9 #4; findings.md §4)

This is the metadata half of the remaining version-signal work. It spends NO grid-download
budget: releaseDate and gridCount are plain metadata services, so nothing here counts against
the twice-per-file-per-Pacific-day cap. It answers two things:

  A. What the releaseDate service actually returns and how to call it — the single-date form, the
     date-range form (one call for a season), the JSON form, the single-slash path caveat (§2),
     and the "populated April 2014 forward only" claim (an older date should come back empty).

  B. Where the provisional/stable boundary sits. PRISM re-models a daily grid up to 8 times over a
     rolling ~6-month window, then it stabilizes; the migration removed the stability token from
     filenames (§2), so the boundary has to be read from the two version services instead. Walking
     the releaseDate range across recent months shows the grid count climb toward 8 and the release
     date settle — that trajectory IS the boundary. We cross-check a few recent dates against the
     standalone gridCount service to confirm the two services agree.

The grid-download double-check (reading .info.txt on a few real grids to confirm the rule) is a
SEPARATE, later step, run only after we agree on the rule this probe derives — not here.

    uv run python probes/probe_release_date.py

It prints what it observed and writes nothing. Copy the findings into probes/findings.md §4 by
hand, then fold the confirmed rule into docs/requirements.md §2.

Wire format learned on the 2026-08-27 run (parsing below relies on it):
  - Non-JSON: one record per line, SPACE-delimited (not tab), five positional fields:
      data_date  release_date  element  grid_count  data_url
  - JSON (?json=true): a positional ARRAY per record (NOT an object), same field order; a range is
    a list of those arrays. So fields are read by position, not by key.
  - A range whose end is past the last available date returns a 200 whose body reads
      "Invalid date: <end>\nValid day ranges for the given month are 1 to <N>"
    so the newest available day of a month is discoverable, and a range must be capped to it.
"""

from __future__ import annotations

import json
import re
from datetime import date as date_cls

from _common import (
    ProbeFetchError,
    fetch_text,
    gridcount_url,
    releasedate_url,
)

ELEMENT = "tmax"
REGION = "us"
RES = "4km"

TODAY = date_cls(2026, 8, 27)  # keep in sync with the session date; caps the recent range

# Dates chosen to exercise each claim about the service.
OLD_STABLE = "20200615"  # years old: grid count should be maxed, release date long settled
PRE_2014 = "20100615"  # before April 2014: §2 claims the service returns an empty line here
RECENT = "20260813"  # ~2 weeks old: expected still provisional (grid count well below 8)
RANGE_START = "20260601"  # a short range, only to prove the range form returns one row per date
RANGE_END = "20260614"

# Positional fields in a releaseDate record (both wire formats share this order).
COL_DATA_DATE, COL_RELEASE, COL_ELEMENT, COL_COUNT, COL_URL = range(5)

# The full daily maximum a grid count climbs to before a grid is considered stable (§2).
GRID_COUNT_MAX = 8

# Day count per month, 2026 (not a leap year). The current month is capped live via the service's
# "valid day ranges" message, so this only needs to be an upper bound.
_MONTH_LENGTHS_2026 = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31}

_VALID_RANGE_RE = re.compile(r"valid day ranges.*?1 to (\d+)", re.IGNORECASE | re.DOTALL)


def _hr(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def show_raw(label: str, url: str) -> None:
    """Fetch a metadata URL and print its raw response, so we see the true wire format rather
    than a parse of it. Used for the syntax-verification calls (A)."""
    print(f"\n{label}\n  GET {url}")
    try:
        text = fetch_text(url)
    except ProbeFetchError as exc:
        print(f"  -> ProbeFetchError: {exc}")
        return
    if text.strip() == "":
        print("  -> EMPTY response (no row).")
        return
    for line in text.splitlines():
        print(f"  | {line!r}")


def parse_rows(text: str) -> list[list[str]]:
    """Parse a releaseDate body (either wire format) into a list of positional records.

    JSON bodies are arrays (a single record is one array; a range is a list of arrays). Non-JSON
    bodies are one space-delimited record per line. Either way we return a list of 5-field lists."""
    stripped = text.strip()
    if not stripped:
        return []
    if stripped.startswith("["):
        parsed = json.loads(stripped)
        if parsed and isinstance(parsed[0], list):
            return [[str(v) for v in row] for row in parsed]
        return [[str(v) for v in parsed]]  # a single-record array
    return [line.split() for line in stripped.splitlines() if line.strip()]


def probe_syntax() -> None:
    """Part A: verify how the releaseDate service is called and what it returns."""
    _hr("A. releaseDate service — syntax and shape")

    show_raw("A1. single date, old stable grid (non-JSON)", releasedate_url(ELEMENT, OLD_STABLE))
    show_raw("A2. single date, recent (still-provisional) grid", releasedate_url(ELEMENT, RECENT))
    show_raw(
        "A3. date RANGE (one call, one row per date)",
        releasedate_url(ELEMENT, RANGE_START, date2=RANGE_END),
    )
    show_raw(
        "A4. same single date as JSON (?json=true)",
        releasedate_url(ELEMENT, OLD_STABLE, as_json=True),
    )
    show_raw(
        "A5. pre-2014 date — §2 predicts an EMPTY line (populated April 2014 forward only)",
        releasedate_url(ELEMENT, PRE_2014),
    )


def _month_bounds(year: int, month: int) -> tuple[str, str]:
    """First and last day of a month as YYYYMMDD (upper bound; the service caps the current one)."""
    return f"{year:04d}{month:02d}01", f"{year:04d}{month:02d}{_MONTH_LENGTHS_2026[month]:02d}"


def fetch_range_rows(start: str, end: str) -> list[list[str]]:
    """Fetch a releaseDate range, backing off once if the end is past the last available day.

    A too-late end returns a 200 whose body names the valid maximum day; we retry capped to it.
    Returns [] on any other non-row body (and prints it) so the walk keeps going."""
    text = fetch_text(releasedate_url(ELEMENT, start, date2=end))
    match = _VALID_RANGE_RE.search(text)
    if match:
        capped_end = f"{end[:6]}{int(match.group(1)):02d}"
        print(f"  ({start}-{end}) past last available day; retrying capped to {capped_end}")
        text = fetch_text(releasedate_url(ELEMENT, start, date2=capped_end))
    try:
        return parse_rows(text)
    except (json.JSONDecodeError, ValueError):
        print(f"  ({start}-{end}) unparseable body: {text[:120]!r}")
        return []


def probe_boundary() -> None:
    """Part B: walk the releaseDate range across recent months and watch the grid count climb to
    its maximum. Consecutive dates with the same (count, release date) are collapsed into one line,
    so the trajectory reads as a handful of segments rather than ~230 rows."""
    _hr("B. provisional/stable boundary — grid count vs data date, 2026")

    rows: list[list[str]] = []
    for month in range(1, TODAY.month + 1):
        start, end = _month_bounds(TODAY.year, month)
        rows.extend(fetch_range_rows(start, end))

    if not rows:
        print("  (no rows returned — check part A parsing)")
        return

    print(f"\n{'data_date span':25s}  {'grid_count':10s}  release_date")
    print("-" * 60)
    latest_stable: str | None = None
    first_provisional: str | None = None
    seg_start = rows[0]
    prev = rows[0]

    def flush(seg_first: list[str], seg_last: list[str]) -> None:
        span = seg_first[COL_DATA_DATE]
        if seg_last[COL_DATA_DATE] != seg_first[COL_DATA_DATE]:
            span = f"{seg_first[COL_DATA_DATE]} .. {seg_last[COL_DATA_DATE]}"
        print(f"{span:25s}  {seg_first[COL_COUNT]:10s}  {seg_first[COL_RELEASE]}")

    for row in rows[1:]:
        same = row[COL_COUNT] == prev[COL_COUNT] and row[COL_RELEASE] == prev[COL_RELEASE]
        if not same:
            flush(seg_start, prev)
            seg_start = row
        prev = row
    flush(seg_start, prev)

    for row in rows:
        count = row[COL_COUNT]
        if count.isdigit() and int(count) >= GRID_COUNT_MAX:
            latest_stable = row[COL_DATA_DATE]
        elif count.isdigit() and int(count) < GRID_COUNT_MAX and first_provisional is None:
            first_provisional = row[COL_DATA_DATE]

    _hr("B. cross-check: does the gridCount service agree with releaseDate's grid count?")
    for check_date in (OLD_STABLE, RECENT):
        try:
            gc = fetch_text(gridcount_url(ELEMENT, check_date, region=REGION)).strip()
        except ProbeFetchError as exc:
            gc = f"ERROR: {exc}"
        print(f"  gridCount service for {check_date}: {gc!r}")

    _hr("B. derived boundary (read against today, 2026-08-27)")
    print(f"  newest data date already at grid count {GRID_COUNT_MAX}: {latest_stable}")
    print(f"  oldest data date still below {GRID_COUNT_MAX} (provisional): {first_provisional}")
    print(
        "  If the count climbs monotonically to 8 as dates get older and the release date stops\n"
        "  advancing at the same point, the stable frontier is the newest date already at 8 —\n"
        "  the provisional_boundary cutoff F4 should return. Record it in findings.md §4."
    )


def main() -> None:
    print("releaseDate probe — metadata only, spends NO grid-download budget.")
    print(f"element={ELEMENT} region={REGION} res={RES}; 'today' = {TODAY.isoformat()}")
    probe_syntax()
    probe_boundary()
    print("\nDone. Copy the findings into probes/findings.md §4, then fold the rule into §2.")


if __name__ == "__main__":
    main()
