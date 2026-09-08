"""The suite's idea of today.

The library reads today from UTC, as it must: a PRISM day ends at 12Z (12:00 UTC), and this
project's rules forbid inferring the day boundary. A test that reads its own from `date.today()`
therefore disagrees with the code it is testing for the hours between UTC midnight and local
midnight. Two tests failed every
evening west of Greenwich and passed on every CI runner, because runners are UTC (issue #36).

So tests ask this instead, and `test_clock.py` fails the suite if one reaches for the local clock
again.
"""

from __future__ import annotations

import datetime as dt


def utc_today() -> dt.date:
    """Today as the library reckons it: the date in UTC, whatever zone the machine sits in."""
    return dt.datetime.now(dt.UTC).date()
