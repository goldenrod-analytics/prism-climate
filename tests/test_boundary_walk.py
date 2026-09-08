"""The releaseDate range walk, and the warning that fires when it fails.

Two changes that belong together, because the bug in the first was reported as a
symptom of the second.

`provisional_boundary` asks for one long range ending today and reads the grid
counts out of the reply. PRISM refuses a range that ends past its newest
published grid, and names the valid range in a plain-text body. The walk reads
that body and re-asks — a good design, and the probe recorded it.

But PRISM writes that refusal three different ways depending on how far past
the end you asked (findings.md §3, verified live 2026-09-02):

    end=20260902 → "Valid day ranges for the given month are 1 to 1"
    end=20261001 → "Valid month ranges for the given year are 1 to 9"
    end=20270115 → "Valid year ranges are 1981 to 2026"

Only the first was handled. Since the walk always ends *today*, the month form
comes back on the first day or two of every month — before PRISM has published
anything in it — the regex misses, the walk returns nothing, and that surfaces
as `GridUnavailable: no stable ... found`, indistinguishable from "no stable
grids exist". It then heals itself once PRISM publishes a day into the month,
so it breaks around the 1st and passes every test run in between.

The fake below models the refusal ladder rather than replaying fixed strings, so
the cases here follow from how the service actually behaves.
"""

from __future__ import annotations

import datetime as _dt
import warnings as _w

import pytest

import prism_climate as pc
from prism_climate._errors import (
    ProvisionalCutoffUnavailable,
    TransientError,
)

from ._clock import utc_today
from .test_init import AREA, FakeFetcher

# Data dates the fake reports as fully re-processed. The newest is the boundary.
STABLE_DATES = ("2026-01-15", "2026-01-31")


def _url_parts(url: str) -> list[str]:
    return url.split("/prism/data/get/releaseDate/")[1].split("?")[0].split("/")


class PrismLikeMetadata:
    """A releaseDate service that refuses an over-long range the way PRISM does.

    Which of the three refusal shapes comes back depends on how far past
    ``newest`` the requested end falls — past the year, past the month, or past
    the day — which is what makes the ladder converge in at most three
    corrections.
    """

    def __init__(self, newest: str) -> None:
        self.newest = newest  # YYYYMMDD
        self.ends: list[str] = []

    def metadata(self, url: str) -> str:
        parts = _url_parts(url)
        element = parts[2]
        end = parts[4] if len(parts) > 4 else parts[3]
        self.ends.append(end)

        if end > self.newest:
            return self._refuse(end)
        return "".join(f"{d} 2026-07-31 {element} 8 https://x\n" for d in STABLE_DATES)

    def _refuse(self, end: str) -> str:
        n_year, n_month, n_day = self.newest[:4], self.newest[4:6], self.newest[6:]
        if end[:4] > n_year:
            return f"Invalid date: {end}\nValid year ranges are 1981 to {n_year}"
        if end[4:6] > n_month:
            return (
                f"Invalid date: {end}\n"
                f"Valid month ranges for the given year are 1 to {int(n_month)}"
            )
        return f"Invalid date: {end}\nValid day ranges for the given month are 1 to {int(n_day)}"

    def grid(self, **kwargs: object) -> object:
        raise AssertionError("the boundary walk must not fetch a grid")


def _boundary(fetcher: object, today: str) -> str:
    return pc.provisional_boundary("tmin", res="800m", _fetcher=fetcher, today=today)


# --- the three refusal shapes ---------------------------------------------------------------


def test_the_month_refusal_caps_and_retries() -> None:
    """The reported bug. The window ends in a month PRISM has not published at
    all, so the *month* form comes back rather than the day form."""
    meta = PrismLikeMetadata(newest="20260831")

    assert _boundary(meta, today="2026-09-01") == "2026-01-31"
    assert meta.ends[0] == "20260901"  # asked for today
    assert meta.ends[-1] == "20260831"  # capped to the newest published day


def test_the_year_refusal_caps_and_retries() -> None:
    """The full ladder: past the year, then past the month, then past the day.
    Three corrections, four requests, and it converges because the service names
    the valid range at every level."""
    meta = PrismLikeMetadata(newest="20260826")

    assert _boundary(meta, today="2027-01-15") == "2026-01-31"
    assert meta.ends == ["20270115", "20261231", "20260831", "20260826"]


def test_a_month_cap_is_followed_by_a_day_cap() -> None:
    """The case a single retry cannot reach, and the reason the fix is a loop
    rather than one more regex: capping the month leaves the day unknown, so the
    retry asks for the last day of that month and gets the day form back."""
    meta = PrismLikeMetadata(newest="20260826")

    assert _boundary(meta, today="2026-09-01") == "2026-01-31"
    assert meta.ends == ["20260901", "20260831", "20260826"]


def test_the_day_refusal_still_works() -> None:
    """The shape that was already handled, kept honest."""
    meta = PrismLikeMetadata(newest="20260826")

    assert _boundary(meta, today="2026-08-31") == "2026-01-31"
    assert meta.ends == ["20260831", "20260826"]


# --- the walk terminates ---------------------------------------------------------------------


def test_the_walk_is_bounded_when_a_service_never_converges() -> None:
    """A service that keeps refusing must stop the walk, not spin it."""

    class NeverConverges:
        def __init__(self) -> None:
            self.calls = 0

        def metadata(self, url: str) -> str:
            self.calls += 1
            # each answer names a valid end one day earlier, so capping never arrives
            day = 28 - self.calls
            return (
                f"Invalid date: 202608{day + 1:02d}\n"
                f"Valid day ranges for the given month are 1 to {day}"
            )

        def grid(self, **kwargs: object) -> object:
            raise AssertionError("no grid here")

    meta = NeverConverges()
    with pytest.raises(ProvisionalCutoffUnavailable):
        _boundary(meta, today="2026-08-31")

    assert meta.calls <= 5, f"the walk made {meta.calls} requests; it must be bounded"


def test_an_unrecognised_body_is_not_retried() -> None:
    """The existing 'genuinely empty answer, not a cap-able refusal' path. A body
    that is neither records nor a refusal we can read must not become a retry
    loop."""

    class Garbage:
        def __init__(self) -> None:
            self.calls = 0

        def metadata(self, url: str) -> str:
            self.calls += 1
            return "Service temporarily unavailable, please try later"

        def grid(self, **kwargs: object) -> object:
            raise AssertionError("no grid here")

    meta = Garbage()
    with pytest.raises(ProvisionalCutoffUnavailable):
        _boundary(meta, today="2026-08-31")

    assert meta.calls == 1


# --- unknown is not stable ---------------------------------------------------------------------


def test_the_boundary_filter_treats_unknown_as_not_stable() -> None:
    """`is_provisional` returns `bool | None` now, and `not None` is `True` — so
    a filter written as `not is_provisional(...)` would count an unknown grid as
    *stable* and let it become the boundary. That is the exact conflation the
    return-type change removes, reappearing one line from where it was removed.

    `ReleaseRecord.grid_count` is typed `int` and the parser only builds a record
    when the count field is a digit, so this cannot happen through the wire
    today. It is pinned so it stays impossible if that ever changes.
    """
    from prism_climate._store import is_provisional

    assert is_provisional(None, "daily") is None
    # the property the filter must have, stated as the filter states it
    assert is_provisional(None, "daily") is not False, (
        "unknown must not read as stable in a `not is_provisional(...)` filter"
    )


# --- the warning says what was observed --------------------------------------------------------


class _NoBoundary(FakeFetcher):
    """Grids download; the per-date lookup answers; the boundary walk finds nothing."""

    def metadata(self, url: str) -> str:
        parts = _url_parts(url)
        if len(parts) > 4:  # a range: this is the boundary walk
            return "Invalid date: 20260101\nValid month ranges for the given year are 1 to 0"
        return super().metadata(url)


class _NoPerDate(FakeFetcher):
    """The boundary walk answers; the per-date lookup fails."""

    def metadata(self, url: str) -> str:
        parts = _url_parts(url)
        if len(parts) > 4:
            return super().metadata(url)
        raise TransientError("releaseDate service unavailable")


def _fetch_with(tmp_path, fetcher):
    return pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=["2025-05-01"],
        geometry=AREA,
        res="800m",
        _fetcher=fetcher,
    )


def test_a_failed_boundary_walk_names_only_the_cutoff(tmp_path) -> None:
    """The message that cost ten minutes of testing a healthy network. It has to
    say what was observed and carry the reason it was swallowed — and it must not
    keep asserting a cause it does not know."""
    with pytest.warns(pc.ProvenanceWarning) as caught:
        _fetch_with(tmp_path, _NoBoundary())

    messages = [str(w.message) for w in caught]
    assert any("prism_provisional_cutoff" in m for m in messages)
    assert not any("prism_release_date" in m for m in messages)
    # the swallowed reason travels with it
    assert any("ProvisionalCutoffUnavailable" in m for m in messages)
    # and the diagnosis that was wrong is gone
    assert not any("metadata service was unavailable" in m for m in messages)


def test_a_failed_per_date_lookup_names_the_per_date_fields(tmp_path) -> None:
    with pytest.warns(pc.ProvenanceWarning) as caught:
        _fetch_with(tmp_path, _NoPerDate())

    messages = [str(w.message) for w in caught]
    assert any("prism_release_date" in m and "prism_grid_count" in m for m in messages)
    assert any("TransientError" in m for m in messages)


def test_both_failing_produces_two_warnings(tmp_path) -> None:
    """They arrive by different paths, and a caller may tolerate one and not the
    other, so they are not one warning."""

    class NeitherWorks(FakeFetcher):
        def metadata(self, url: str) -> str:
            raise TransientError("releaseDate service unavailable")

    with pytest.warns(pc.ProvenanceWarning) as caught:
        _fetch_with(tmp_path, NeitherWorks())

    # filtered by category: the geo stack emits its own deprecation warnings in here too
    messages = [str(w.message) for w in caught if issubclass(w.category, pc.ProvenanceWarning)]
    assert len(messages) == 2, messages
    assert any("prism_provisional_cutoff" in m for m in messages)
    assert any("prism_release_date" in m for m in messages)


def test_the_grid_is_still_stored_when_provenance_is_missing(tmp_path) -> None:
    """Existing behaviour, re-asserted against the new message so the rewrite
    cannot quietly change the store path."""

    class NeitherWorks(FakeFetcher):
        def metadata(self, url: str) -> str:
            raise TransientError("releaseDate service unavailable")

    with pytest.warns(pc.ProvenanceWarning):
        dest = _fetch_with(tmp_path, NeitherWorks())

    da = dest.to_dataarray("tmin")
    assert da.attrs["prism_element"] == "tmin"
    assert "prism_provisional_cutoff" not in da.attrs
    assert "prism_release_date" not in da.coords


def test_the_message_names_only_the_fields_that_are_absent() -> None:
    """A partial absence — release date present, grid count missing — cannot be
    produced through the fetch path today, because both fields come from one
    `ReleaseRecord` and the parser only builds one when the count field is a
    digit. So the message builder is exercised directly, to pin that it reads the
    absent set rather than hardcoding the pair.
    """
    from prism_climate import _provenance_gap_message

    message = _provenance_gap_message(
        element="tmin",
        date="20250501",
        fields=["prism_grid_count"],
        source="per-date releaseDate lookup",
        reason="TransientError: releaseDate service unavailable",
    )

    assert "prism_grid_count" in message
    assert "prism_release_date" not in message


# --- the two fixes, end to end -----------------------------------------------------------------


def test_a_fetch_finds_the_cutoff_when_this_month_is_unpublished(tmp_path) -> None:
    """The single most valuable test here: it proves the reported symptom is
    gone, rather than that a regex now matches a string.

    The fake's newest published grid is the last day of *last* month, whatever
    today is — which is the state PRISM was in on 1 September 2026, and the state
    it is in for the first day or two of every month. The walk therefore asks for
    an end in a month with nothing published and gets the month-shaped refusal.

    Before the fix that returned no records, the cutoff came back absent, and a
    ProvenanceWarning fired on every fetch while the service was healthy
    throughout. Here the warning is turned into an error, so a single one fails
    the test.
    """
    today = utc_today()
    first_of_this_month = today.replace(day=1)
    last_month_end = first_of_this_month - _dt.timedelta(days=1)
    upstream = PrismLikeMetadata(newest=last_month_end.strftime("%Y%m%d"))

    class ThisMonthUnpublished(FakeFetcher):
        def metadata(self, url: str) -> str:
            if len(_url_parts(url)) > 4:  # the boundary walk
                return upstream.metadata(url)
            return super().metadata(url)

    with _w.catch_warnings():
        _w.simplefilter("error", pc.ProvenanceWarning)
        dest = _fetch_with(tmp_path, ThisMonthUnpublished())

    da = dest.to_dataarray("tmin")
    assert da.sel(time="2025-05-01").coords["prism_provisional_cutoff"].item() == "2026-01-31"
    # the walk really did have to climb the ladder, rather than succeeding first try
    assert len(upstream.ends) > 1
