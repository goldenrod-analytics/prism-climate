"""What a fetch does when PRISM has no grid for one of the dates asked for.

PRISM's record has genuine gaps. Until now the first one ended the whole range:
everything already downloaded stayed on disk, which is good, but the caller was
left writing a loop with one iteration per gap and no way to know how many were
coming.

So a fetch now attempts **every** date, collects the ones PRISM has no grid for,
and raises once at the end carrying the whole list. One call, one catch, and
nothing left to retry — every grid PRISM actually has is already on disk when
the exception arrives.

Two things this deliberately does not become. It does not stop raising: gap
tolerance and imputation are the caller's job (`GridUnavailable`'s docstring
says so, and it is still true), and a destination with holes in it should only
be reachable through code that visibly caught something. And "keep going" means
past *this grid does not exist*, not past *the network fell over* — a
`TransientError` still aborts on the spot, or an outage on day three of a
sixteen-thousand-day backfill would report the remaining fifteen thousand as
absent, which is both false and expensive.

The exception is one type for every fetch, single-date included. A caller that
had to ask "how many dates did I request?" before it could read the failure
would be branching on shape again — the same thing promoting per-date provenance
for one date as for many removed, and it lands in the same place: the repair
pass that re-fetches one revised day.
"""

from __future__ import annotations

import warnings

import pytest

import prism_climate as pc
from prism_climate._errors import (
    GridUnavailable,
    IncompleteFetch,
    PermanentError,
    PrismClimateError,
    TransientError,
)

from .test_init import AREA, FakeFetcher

MAY = [f"2025-05-{day:02d}" for day in range(1, 6)]


class GapAt(FakeFetcher):
    """PRISM has no grid for the named dates; everything else downloads."""

    def __init__(self, *missing: str) -> None:
        super().__init__()
        self.missing = set(missing)

    def grid(self, *, ftp_url: str, mirror_url: str):
        base = ftp_url.rsplit("/", 1)[-1]
        date = base.removesuffix(".zip").rsplit("_", 1)[-1]
        if date in self.missing:
            self.grid_calls.append(f"gap:{date}")
            raise GridUnavailable(f"no grid for {date}")
        return super().grid(ftp_url=ftp_url, mirror_url=mirror_url)


def _fetch(tmp_path, fetcher, dates=None, **kwargs):
    return pc.fetch(
        tmp_path / "nm",
        element=kwargs.pop("element", "tmin"),
        dates=dates if dates is not None else MAY,
        geometry=AREA,
        res="800m",
        _fetcher=fetcher,
        **kwargs,
    )


def test_a_gap_no_longer_ends_the_range(tmp_path) -> None:
    """The whole change: days four and five must be on disk. Before this they
    were never attempted."""
    fake = GapAt("20250503")

    with pytest.raises(IncompleteFetch) as caught:
        _fetch(tmp_path, fake)

    assert [k[3] for k in caught.value.missing] == ["20250503"]
    assert [k[3] for k in caught.value.stored] == ["20250501", "20250502", "20250504", "20250505"]

    dest = pc.open(tmp_path / "nm")
    assert sorted(info.data_date for info in dest.release_info()) == [
        "20250501",
        "20250502",
        "20250504",
        "20250505",
    ]


def test_every_gap_is_reported_not_just_the_first(tmp_path) -> None:
    """Reporting only the first is what forced a loop with one iteration per gap,
    and over a multi-decade backfill you cannot know how many are coming."""
    fake = GapAt("20250502", "20250504")

    with pytest.raises(IncompleteFetch) as caught:
        _fetch(tmp_path, fake)

    assert [k[3] for k in caught.value.missing] == ["20250502", "20250504"]


def test_a_single_date_fetch_raises_the_same_type(tmp_path) -> None:
    """Proposed the other way round, and decided against: a caller must not have
    to know how many dates it asked for before it can read the failure. `missing`
    is a one-element list, and a one-element list is still a list."""
    fake = GapAt("20250501")

    with pytest.raises(IncompleteFetch) as caught:
        _fetch(tmp_path, fake, dates=["2025-05-01"])

    assert [k[3] for k in caught.value.missing] == ["20250501"]
    assert caught.value.stored == []


def test_a_transient_failure_still_aborts_on_the_spot(tmp_path) -> None:
    """The distinction that makes collecting safe. An outage is not a gap, and
    treating it as one would report every remaining date as absent from PRISM's
    record — false, and on a long backfill expensive."""

    class DropsOut(FakeFetcher):
        def grid(self, *, ftp_url: str, mirror_url: str):
            base = ftp_url.rsplit("/", 1)[-1]
            date = base.removesuffix(".zip").rsplit("_", 1)[-1]
            if date >= "20250503":
                raise TransientError("connection reset")
            return super().grid(ftp_url=ftp_url, mirror_url=mirror_url)

    fake = DropsOut()
    with pytest.raises(TransientError):
        _fetch(tmp_path, fake)

    # the dates after the failure were never attempted, and are not reported missing
    assert fake.grid_calls == ["tmin:20250501", "tmin:20250502"]


def test_a_complete_range_raises_nothing(tmp_path) -> None:
    dest = _fetch(tmp_path, FakeFetcher())

    assert len(dest.release_info()) == 5


def test_missing_names_the_element_as_well_as_the_date(tmp_path) -> None:
    """A date missing for one variable and present for another is a real case in
    a two-variable fetch, and bare dates cannot express it."""

    class OnlyTmaxMissing(FakeFetcher):
        def grid(self, *, ftp_url: str, mirror_url: str):
            base = ftp_url.rsplit("/", 1)[-1]
            _, element, _region, _res, date_zip = base.split("_", 4)
            if element == "tmax" and date_zip.removesuffix(".zip") == "20250502":
                raise GridUnavailable("no tmax for 20250502")
            return super().grid(ftp_url=ftp_url, mirror_url=mirror_url)

    with pytest.raises(IncompleteFetch) as caught:
        _fetch(tmp_path, OnlyTmaxMissing(), dates=MAY[:3], element=["tmin", "tmax"])

    assert [(k[0], k[3]) for k in caught.value.missing] == [("tmax", "20250502")]


def test_it_is_catchable_as_the_broader_errors(tmp_path) -> None:
    """Existing handlers must keep working."""
    with pytest.raises(PermanentError):
        _fetch(tmp_path, GapAt("20250503"))

    with pytest.raises(PrismClimateError):
        _fetch(tmp_path / "second", GapAt("20250503"))


# --- where this meets what was already there -----------------------------------------------------


def test_re_running_skips_what_landed_and_re_attempts_the_gap(tmp_path) -> None:
    """The interaction the backfill actually depends on. Resumability was built
    for the abort case; collecting changes what a re-run encounters."""
    fake = GapAt("20250503")
    with pytest.raises(IncompleteFetch):
        _fetch(tmp_path, fake)

    again = GapAt("20250503")
    with pytest.raises(IncompleteFetch) as caught:
        _fetch(tmp_path, again)

    # only the gap is re-attempted; the four already on disk are not re-downloaded
    assert again.grid_calls == ["gap:20250503"]
    assert [k[3] for k in caught.value.missing] == ["20250503"]
    assert caught.value.stored == []


def test_a_gap_that_later_appears_is_picked_up(tmp_path) -> None:
    """The other half: once PRISM publishes it, a re-run stores it and raises
    nothing."""
    with pytest.raises(IncompleteFetch):
        _fetch(tmp_path, GapAt("20250503"))

    healed = FakeFetcher()
    dest = _fetch(tmp_path, healed)

    assert healed.grid_calls == ["tmin:20250503"]
    assert len(dest.release_info()) == 5


def test_a_still_missing_gap_does_not_warn_that_everything_is_present(tmp_path) -> None:
    """Re-run a range whose gap is still a gap and nothing downloads at all, so
    the old trigger — "nothing was fetched" — would have fired a warning saying
    every requested grid is stored, while the exception said one was missing.
    Two contradictory statements about one call. The trigger is now "every
    requested grid *is* stored"."""
    with pytest.raises(IncompleteFetch):
        _fetch(tmp_path, GapAt("20250503"))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(IncompleteFetch):
            _fetch(tmp_path, GapAt("20250503"))

    assert not [w for w in caught if issubclass(w.category, pc.AlreadyPresentWarning)]


def test_everything_present_still_warns(tmp_path) -> None:
    """The warning's real case has to survive the change of trigger."""
    _fetch(tmp_path, FakeFetcher())

    with pytest.warns(pc.AlreadyPresentWarning):
        _fetch(tmp_path, FakeFetcher())


def test_a_provenance_gap_and_a_missing_grid_both_surface(tmp_path) -> None:
    """Both can happen in one fetch. The warning must still fire, and the
    exception must still carry a complete `stored` list — including the grids
    stored without provenance."""

    class GapAndNoMetadata(GapAt):
        def metadata(self, url: str) -> str:
            raise TransientError("releaseDate service unavailable")

    with pytest.warns(pc.ProvenanceWarning):
        with pytest.raises(IncompleteFetch) as caught:
            _fetch(tmp_path, GapAndNoMetadata("20250503"))

    assert len(caught.value.stored) == 4


def test_a_failed_boundary_walk_is_not_reported_as_a_missing_grid(tmp_path) -> None:
    """The walk runs inside the fetch loop and its failure is swallowed into a
    warning. It must not be mistaken for a grid PRISM does not have."""

    class NoBoundary(FakeFetcher):
        def metadata(self, url: str) -> str:
            parts = url.split("/releaseDate/")[1].split("/")
            if len(parts) > 4:
                return "Invalid date: 20260101\nValid month ranges for the given year are 1 to 0"
            return super().metadata(url)

    with pytest.warns(pc.ProvenanceWarning):
        dest = _fetch(tmp_path, NoBoundary())

    assert len(dest.release_info()) == 5  # nothing was treated as missing


def test_the_message_does_not_claim_prism_lacks_the_grid(tmp_path) -> None:
    """The message used to open "PRISM has no grid for N of the M requested",
    which asserts a thing that does not happen: the record has no gaps
    (findings.md §7). A wrong cause stated as fact is what sent a consumer to
    plan an imputation path for a condition that does not arise.
    """
    with pytest.raises(IncompleteFetch) as caught:
        _fetch(tmp_path, GapAt("20250503"))

    message = str(caught.value)
    assert "would not serve" in message
    assert "no grid" not in message
    assert "no gaps" in message  # says the opposite, explicitly
