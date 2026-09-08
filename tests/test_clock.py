"""The suite must read today from the same clock the library does.

The library reads today from UTC. When a test read its own from the local clock, the two
disagreed for the hours between UTC midnight and local midnight, and two tests failed every
evening in a zone west of Greenwich. Nothing caught it: CI runners are UTC, so there the two
clocks never disagree (issue #36).

These run the affected tests in zones that *do* disagree with UTC, in both directions, and fail
the suite if any test reaches for the local clock again.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent

# POSIX zone strings, whose offset is what you add to local time to get UTC — so the sign reads
# backwards from the name. Chosen as the extremes of the inhabited range: Niue at UTC-11, where
# the local date lags UTC, and New Zealand in daylight time at UTC+13, where it leads. At every
# instant exactly one of them disagrees with UTC, and they never agree with each other.
BEHIND = "NUT11"  # UTC-11
AHEAD = "NZDT-13"  # UTC+13

# The tests that failed, named the way pytest names them.
AFFECTED = [
    f"{TESTS / 'test_unpublished_and_systematic.py'}::test_a_range_ending_today_does_not_raise",
    f"{TESTS / 'test_unpublished_and_systematic.py'}"
    "::test_the_unpublished_dates_are_warned_about_not_hidden",
]


def _in_zone(tz: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the interpreter in a fixed zone.

    The zone has to be set before the process starts: Windows has no `time.tzset`, so changing
    `TZ` in a running interpreter moves nothing there.
    """
    return subprocess.run(
        [sys.executable, *args],
        cwd=TESTS.parent,
        # The child writes the console's code page by default, and these docstrings are not
        # all ASCII; without this its output comes back undecodable on Windows.
        env={**os.environ, "TZ": tz, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


@pytest.mark.parametrize("tz", [BEHIND, AHEAD], ids=["utc-11", "utc+13"])
def test_the_affected_tests_pass_in_a_zone_that_disagrees_with_utc(tz: str) -> None:
    """The failure in the issue, and its mirror image.

    At UTC-11 the local date lags, which is how the two tests failed. At UTC+13 it leads, which
    is worse than a failure: the fixture asks for a date PRISM's stand-in has already published,
    so the tests pass while testing something other than the boundary they name.
    """
    result = _in_zone(tz, "-m", "pytest", "-q", "-p", "no:cacheprovider", *AFFECTED)
    assert result.returncode == 0, result.stdout + result.stderr


REPORT = (
    "import datetime as dt;"
    "from tests._clock import utc_today;"
    "print(utc_today().isoformat(), dt.date.today().isoformat())"
)


def test_the_helper_ignores_the_zone_where_the_local_clock_does_not() -> None:
    """The property the bug turned on, asserted where the two clocks actually differ.

    The two zones are 24 hours apart, so their local dates never match. `utc_today` returns the
    same date in both, which is the whole point of it.
    """
    behind = _in_zone(BEHIND, "-c", REPORT).stdout.split()
    ahead = _in_zone(AHEAD, "-c", REPORT).stdout.split()

    assert behind and ahead, "the report did not run"
    assert behind[0] == ahead[0], "utc_today moved with the machine's zone"
    assert behind[1] != ahead[1], "the local clock did not differ; the zones are wrong"


DESCRIBE_THE_RULE = {"_clock.py", "test_clock.py"}
LOCAL_CLOCK = re.compile(r"\bdate\.today\(|\bdatetime\.now\(\s*\)|\butcnow\(")


def test_no_test_reads_the_local_clock() -> None:
    """The next test to need a date will reach for `date.today()`, because that is the obvious
    thing to write. This is what says no.

    The two files that define the rule are skipped, because both name the call to explain it.
    """
    offenders = [
        f"{path.name}:{number}: {line.strip()}"
        for path in sorted(TESTS.glob("*.py"))
        if path.name not in DESCRIBE_THE_RULE
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if LOCAL_CLOCK.search(line)
    ]
    assert not offenders, (
        "these read the machine's clock; use tests._clock.utc_today instead:\n"
        + "\n".join(offenders)
    )
