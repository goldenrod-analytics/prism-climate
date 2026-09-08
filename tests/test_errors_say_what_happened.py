"""Each failure says what actually happened.

Six places raised `GridUnavailable`. Two are the real thing — we asked PRISM's
server for a file and it said no. The other four borrowed the name for quite
different situations, and the borrowing had a practical cost: `except
GridUnavailable` around a read also caught "you asked this folder for a variable
it does not hold", which is a mistake in the caller's own code and has nothing
to do with PRISM.

Each now says what it is.
"""

from __future__ import annotations

import datetime as dt

import pytest

import prism_climate as pc
from prism_climate._errors import (
    DateNotYetPublished,
    ElementNotStored,
    FileTreeUnavailable,
    GridUnavailable,
    PrismClimateError,
    ProvisionalCutoffUnavailable,
)

from ._clock import utc_today
from .test_init import AREA, FakeFetcher


def test_asking_a_destination_for_a_variable_it_does_not_hold(tmp_path) -> None:
    """Nothing to do with PRISM: the fetch worked, and the caller asked for the
    wrong thing afterwards. It used to raise GridUnavailable, so a caller
    guarding a read against PRISM problems caught their own typo instead."""
    dest = pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=["2025-05-01"],
        geometry=AREA,
        res="800m",
        _fetcher=FakeFetcher(),
    )

    with pytest.raises(ElementNotStored, match="tmax"):
        dest.to_dataarray("tmax")

    # and it is no longer confusable with a fetch failure
    assert not issubclass(ElementNotStored, GridUnavailable)


def test_asking_only_for_dates_that_are_not_out_yet(tmp_path) -> None:
    """Not a missing grid — a request that cannot be satisfied yet. Re-running
    once PRISM publishes is the fix, and the message says so."""
    future = (utc_today() + dt.timedelta(days=5)).isoformat()

    class Published(FakeFetcher):
        def grid(self, *, ftp_url: str, mirror_url: str):
            raise GridUnavailable("not out yet")

        def metadata(self, url: str) -> str:
            parts = url.split("/releaseDate/")[1].split("/")
            end = parts[4] if len(parts) > 4 else parts[3]
            newest = (utc_today() - dt.timedelta(days=1)).strftime("%Y%m%d")
            if end > newest:
                return (
                    f"Invalid date: {end}"
                    + chr(10)
                    + f"Valid day ranges for the given month are 1 to {int(newest[6:])}"
                )
            return super().metadata(url)

    with pytest.raises(DateNotYetPublished):
        pc.fetch(
            tmp_path / "nm",
            element="tmin",
            dates=[future],
            geometry=AREA,
            res="800m",
            _fetcher=Published(),
        )


def test_the_search_for_the_newest_settled_grid_coming_back_empty() -> None:
    """A metadata result, not a missing file. `provisional_boundary` asks which
    dates have finished PRISM's revision climb; an empty answer means the service
    could not tell us, not that a grid is absent."""

    class NoRecords:
        def metadata(self, url: str) -> str:
            return "Service temporarily unavailable"

        def grid(self, **kwargs: object) -> object:
            raise AssertionError("no grid here")

    with pytest.raises(ProvisionalCutoffUnavailable):
        pc.provisional_boundary("tmin", res="800m", _fetcher=NoRecords(), today="2026-08-31")


def test_a_run_of_unserved_dates_says_something_is_broken(tmp_path) -> None:
    """PRISM's record has no gaps, so five in a row is a fault — the tree
    restructured, the mirror down, or a combination it does not serve. Saying
    "grid unavailable" five times understates it."""

    class NothingServed(FakeFetcher):
        def grid(self, *, ftp_url: str, mirror_url: str):
            raise GridUnavailable("no file (HTTP 404)")

    with pytest.raises(FileTreeUnavailable):
        pc.fetch(
            tmp_path / "nm",
            element="tmin",
            dates=[f"2025-05-{d:02d}" for d in range(1, 20)],
            geometry=AREA,
            res="800m",
            _fetcher=NothingServed(),
        )


def test_every_one_is_still_a_prism_climate_error() -> None:
    """Splitting them must not escape the hierarchy — a caller with one broad
    guard keeps working."""
    for error in (
        ElementNotStored,
        DateNotYetPublished,
        ProvisionalCutoffUnavailable,
        FileTreeUnavailable,
    ):
        assert issubclass(error, PrismClimateError), error


def test_the_run_of_failures_is_still_catchable_as_a_fetch_failure() -> None:
    """It is a fetch failure, only a worse one, so an existing
    `except GridUnavailable` around a fetch keeps working."""
    assert issubclass(FileTreeUnavailable, GridUnavailable)
