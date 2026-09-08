"""Asking for a date PRISM has not published yet, and telling that from a fault.

Both of these follow from findings §7: PRISM's daily record has **no gaps**.
29,218 element-days were enumerated against the calendar and every one is
served. So for an in-range date that is already published, PRISM has the grid,
and a `404` means something else.

That falsifies the premise `IncompleteFetch` was built on, and leaves its
behaviour wrong at both ends.

**At the live edge.** Nothing rejects an unpublished date, and PRISM runs about
a day behind. So `fetch(start=..., end=today)` — the natural thing to write —
`404`s on today's grid, collects it as missing, and raises. Every run, forever.
A nightly job would take an exception every night for an entirely normal
condition, which teaches whoever maintains it to catch and ignore
`IncompleteFetch` — and then a real fault is swallowed too. A date that is not
published *yet* is not missing; it is early.

**At the other end.** With gaps ruled out, the remaining ways to get a mid-range
`404` are a request built wrong or a fault in the tree or mirror. Both are
systematic: every date fails. Collecting them means attempting all 16,000 before
saying so, where aborting at the first would have said it immediately.

So: cap a range at what PRISM has actually published, and stop collecting once
absences stop looking like anomalies.
"""

from __future__ import annotations

import datetime as dt
import warnings

import pytest

import prism_climate as pc
from prism_climate._errors import (
    DateNotYetPublished,
    GridUnavailable,
    IncompleteFetch,
    TransientError,
)

from ._clock import utc_today
from .test_init import AREA, FakeFetcher

TODAY = utc_today()
YESTERDAY = TODAY - dt.timedelta(days=1)
HISTORICAL = ["2025-05-01", "2025-05-02", "2025-05-03"]


def _iso(d: dt.date) -> str:
    return d.isoformat()


class PublishedThrough(FakeFetcher):
    """PRISM has published up to ``newest`` and no further.

    Dates after it `404` from the file tree, and the releaseDate service refuses a range ending
    past it in the day-form PRISM actually uses (findings §4).
    """

    def __init__(self, newest: dt.date) -> None:
        super().__init__()
        self.newest = newest.strftime("%Y%m%d")
        self.metadata_calls: list[str] = []

    def grid(self, *, ftp_url: str, mirror_url: str):
        date = ftp_url.rsplit("/", 1)[-1].removesuffix(".zip").rsplit("_", 1)[-1]
        if date > self.newest:
            raise GridUnavailable(f"no file for {date} (HTTP 404)")
        return super().grid(ftp_url=ftp_url, mirror_url=mirror_url)

    def metadata(self, url: str) -> str:
        self.metadata_calls.append(url)
        parts = url.split("/releaseDate/")[1].split("/")
        end = parts[4] if len(parts) > 4 else parts[3]
        if end > self.newest:
            return (
                f"Invalid date: {end}\n"
                f"Valid day ranges for the given month are 1 to {int(self.newest[6:])}"
            )
        return super().metadata(url)


def _fetch(tmp_path, fetcher, dates, **kwargs):
    return pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=dates,
        geometry=AREA,
        res="800m",
        _fetcher=fetcher,
        **kwargs,
    )


# --- a date that is early, not missing --------------------------------------------------------


def test_a_range_ending_today_does_not_raise(tmp_path) -> None:
    """The case that would otherwise raise on every run of a daily job."""
    fake = PublishedThrough(YESTERDAY)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", pc.ProvenanceWarning)
        dest = _fetch(
            tmp_path, fake, [_iso(YESTERDAY - dt.timedelta(days=2)), _iso(YESTERDAY), _iso(TODAY)]
        )

    stored = {info.data_date for info in dest.release_info()}
    assert YESTERDAY.strftime("%Y%m%d") in stored
    assert TODAY.strftime("%Y%m%d") not in stored


def test_the_unpublished_dates_are_warned_about_not_hidden(tmp_path) -> None:
    """Silence would be a partial result delivered as if it were whole, which is
    the thing this library refuses everywhere else."""
    fake = PublishedThrough(YESTERDAY)

    with pytest.warns(pc.NotYetPublishedWarning) as caught:
        _fetch(tmp_path, fake, [_iso(YESTERDAY), _iso(TODAY)])

    message = str(caught[0].message)
    assert TODAY.strftime("%Y%m%d") in message
    assert YESTERDAY.strftime("%Y%m%d") in message  # names how far PRISM has got


def test_a_wholly_unpublished_range_raises_rather_than_fetching_nothing(tmp_path) -> None:
    """Capping everything away is not a successful fetch of zero grids."""
    fake = PublishedThrough(YESTERDAY)
    future = _iso(TODAY + dt.timedelta(days=3))

    with pytest.raises(DateNotYetPublished):
        _fetch(tmp_path, fake, [future])


def test_a_historical_range_asks_nothing_extra(tmp_path) -> None:
    """The record behind today is complete (findings §7), so there is nothing to
    cap and no reason to spend a metadata call discovering that."""
    fake = PublishedThrough(YESTERDAY)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        _fetch(tmp_path, fake, HISTORICAL)

    # A historical fetch still queries metadata — the boundary walk (a *range*) and the per-date
    # release record (single dates, all historical). What it must not do is ask about *today*,
    # which is the publication-cap question and the only reason to spend that call.
    today = TODAY.strftime("%Y%m%d")
    single_date_asks = [
        url.split("/releaseDate/")[1].split("/")
        for url in fake.metadata_calls
        if len(url.split("/releaseDate/")[1].split("/")) == 4
    ]
    assert not [parts for parts in single_date_asks if parts[3] == today], (
        "a historical fetch asked how far PRISM has published; there is nothing to cap"
    )


def test_when_metadata_cannot_answer_the_date_is_attempted_as_before(tmp_path) -> None:
    """The cap is best-effort like every other metadata read. If the service is
    down we cannot know how far PRISM has got, so we try, and an absence is
    reported the way it was before."""

    class NoMetadata(PublishedThrough):
        def metadata(self, url: str) -> str:
            raise TransientError("releaseDate service unavailable")

    fake = NoMetadata(YESTERDAY)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", pc.ProvenanceWarning)
        with pytest.raises(IncompleteFetch) as caught:
            _fetch(tmp_path, fake, [_iso(YESTERDAY), _iso(TODAY)])

    assert [k[3] for k in caught.value.missing] == [TODAY.strftime("%Y%m%d")]


# --- an absence that looks systematic ------------------------------------------------------------


def test_consecutive_absences_stop_the_fetch(tmp_path) -> None:
    """With gaps ruled out, a run of absences is a fault rather than data — a
    request built wrong, or the tree or mirror down. Collecting them all means
    16,000 futile requests before saying so."""

    class NothingServed(FakeFetcher):
        def __init__(self) -> None:
            super().__init__()
            self.attempts = 0

        def grid(self, *, ftp_url: str, mirror_url: str):
            self.attempts += 1
            raise GridUnavailable("no file (HTTP 404)")

    fake = NothingServed()
    many = [f"2025-05-{day:02d}" for day in range(1, 29)]

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(GridUnavailable, match="consecutive"):
            _fetch(tmp_path, fake, many)

    assert fake.attempts < 10, f"attempted {fake.attempts} before stopping"


def test_scattered_absences_do_not_trip_the_guard(tmp_path) -> None:
    """The guard is about a *run* of failures. Isolated ones are still collected
    and reported together, which is what the range behaviour is for."""

    class TwoAbsent(FakeFetcher):
        def grid(self, *, ftp_url: str, mirror_url: str):
            date = ftp_url.rsplit("/", 1)[-1].removesuffix(".zip").rsplit("_", 1)[-1]
            if date in {"20250503", "20250510"}:
                raise GridUnavailable(f"no file for {date}")
            return super().grid(ftp_url=ftp_url, mirror_url=mirror_url)

    dates = [f"2025-05-{day:02d}" for day in range(1, 15)]

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(IncompleteFetch) as caught:
            _fetch(tmp_path, TwoAbsent(), dates)

    assert [k[3] for k in caught.value.missing] == ["20250503", "20250510"]


def test_the_run_counter_resets_on_success(tmp_path) -> None:
    """Two absences either side of a success are not a run of two."""

    class AlternatingAbsent(FakeFetcher):
        def grid(self, *, ftp_url: str, mirror_url: str):
            date = ftp_url.rsplit("/", 1)[-1].removesuffix(".zip").rsplit("_", 1)[-1]
            if int(date[-2:]) % 2 == 0:
                raise GridUnavailable(f"no file for {date}")
            return super().grid(ftp_url=ftp_url, mirror_url=mirror_url)

    dates = [f"2025-05-{day:02d}" for day in range(1, 13)]

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(IncompleteFetch) as caught:
            _fetch(tmp_path, AlternatingAbsent(), dates)

    assert len(caught.value.missing) == 6  # every even day, none of them consecutive
