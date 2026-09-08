"""Reading a destination whose grids disagree about what provenance they carry (todo item 9).

A fetch that cannot reach PRISM's metadata service stores the grid anyway and leaves
the version fields absent — deliberate, warned about at fetch, and written into the
contract as "these three may be absent". A later fetch into the same destination while
the service is up stores them.

The destination then holds grids that disagree about which fields they have, and until
this was fixed it could not be read at all: `to_dataarray` raised
`ValueError: coordinate 'prism_release_date' not present in all datasets` out of
xarray's internals, naming nothing a caller could act on, and none of the destination
came back — not even the dates that were fine.

**A field that is not on every grid is left off the cube, with a warning.** That is the
contract's existing rule for these fields applied one level up: if the cube cannot say
a field for every date, it does not claim it for any. The per-grid truth stays in
`release_info()`, which reads the manifest and is untouched by this, so nothing is lost
— it is just not on the array. The alternative, filling the gaps with `None`, invents a
per-date "unknown" the contract does not have and turns `prism_grid_count` from an
integer coordinate into an object one.
"""

from __future__ import annotations

import warnings
from contextlib import contextmanager

import pytest
import xarray.testing as xrt
from shapely.geometry import mapping

import prism_climate as pc
from prism_climate._errors import ProvenanceWarning
from prism_climate._store import Store

from .test_cube_assembly import CELL, NORTH, WEST, _area, _destination, _joined, _write

VERSIONED = {"release_date": "2024-05-10", "grid_count": 8, "provisional_cutoff": "2024-01-01"}
NO_VERSION = {"release_date": None, "grid_count": None, "provisional_cutoff": None}
PATCHY = ("prism_release_date", "prism_grid_count", "prism_provisional_cutoff")


def _provenance_messages(caught) -> list[str]:
    """Only our warnings. `pytest.warns` collects everything, dependencies included."""
    return [str(w.message) for w in caught if issubclass(w.category, ProvenanceWarning)]


@contextmanager
def warnings_are_errors():
    """Assert the quiet cases really are quiet: a warning in here fails the test."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", ProvenanceWarning)
        yield


def _patchy(tmp_path, *, dates_with, dates_without, side: int = 6):
    """A destination where the metadata service was reachable for some dates and not others."""
    store = Store.create(
        tmp_path / "dest", region="us", resolution="800m", geometry=mapping(_area(side))
    )
    index = 0
    for date in dates_with:
        _write(store, date, index=index, side=side, **VERSIONED)
        index += 1
    for date in dates_without:
        _write(store, date, index=index, side=side, **NO_VERSION)
        index += 1
    return pc.open(tmp_path / "dest")


# --- it reads at all --------------------------------------------------------------------------


def test_a_destination_with_patchy_provenance_can_be_read(tmp_path) -> None:
    dest = _patchy(tmp_path, dates_with=["20240501", "20240502"], dates_without=["20240503"])

    with pytest.warns(ProvenanceWarning):
        cube = dest.to_dataarray("tmin")

    assert cube.sizes["time"] == 3
    assert cube.attrs["units"] == "degC"


def test_the_fields_that_are_not_on_every_grid_are_left_off_entirely(tmp_path) -> None:
    """Off the coordinates *and* off the attributes.

    Leaving one in the attributes would be worse than the error it replaces: the cube
    would carry the first grid's release date as a single value describing every date,
    which is the collision that promoting these fields to a `time` coordinate exists to
    prevent.
    """
    dest = _patchy(tmp_path, dates_with=["20240501"], dates_without=["20240502"])

    with pytest.warns(ProvenanceWarning):
        cube = dest.to_dataarray("tmin")

    for name in PATCHY:
        assert name not in cube.coords, name
        assert name not in cube.attrs, name


def test_the_fields_every_grid_carries_are_untouched(tmp_path) -> None:
    """Only what is missing goes. A fetch always records the hash, the fetch time and the
    dataset type, so those stay per-date coordinates with their own values."""
    dest = _patchy(tmp_path, dates_with=["20240501"], dates_without=["20240502"])

    with pytest.warns(ProvenanceWarning):
        cube = dest.to_dataarray("tmin")

    for name in ("content_sha256", "fetch_datetime", "prism_dataset_type"):
        assert name in cube.coords, name
    assert len(set(cube.coords["content_sha256"].values.tolist())) == 2


def test_the_warning_names_the_dates_and_where_the_truth_still_is(tmp_path) -> None:
    dest = _patchy(tmp_path, dates_with=["20240501"], dates_without=["20240502", "20240503"])

    with pytest.warns(ProvenanceWarning) as caught:
        dest.to_dataarray("tmin")

    messages = _provenance_messages(caught)
    assert len(messages) == 1, "the three version fields travel together, so they warn together"
    message = messages[0]
    assert "prism_release_date" in message
    assert "20240502" in message and "20240503" in message
    assert "release_info" in message, "point the reader at where the per-grid values still are"


def test_the_manifest_still_reports_the_truth_per_grid(tmp_path) -> None:
    """Nothing is lost, it is only not on the array — which is the whole reason dropping
    the coordinate is an acceptable answer rather than a destructive one."""
    dest = _patchy(tmp_path, dates_with=["20240501"], dates_without=["20240502"])

    info = {r.data_date: r.release_date for r in dest.release_info(element="tmin")}

    assert info == {"20240501": "2024-05-10", "20240502": None}


# --- the cases that are not patchy at all -----------------------------------------------------


def test_a_destination_where_no_grid_has_the_metadata_reads_without_a_warning(tmp_path) -> None:
    """Nothing is being dropped: every grid agrees it has nothing. Warning here would cry
    wolf on a destination that is merely fetched offline."""
    dest = _destination(tmp_path, ["20240501", "20240502"], side=6, **NO_VERSION)

    with warnings_are_errors():
        cube = dest.to_dataarray("tmin")

    for name in PATCHY:
        assert name not in cube.coords


def test_a_fully_versioned_destination_is_unchanged(tmp_path) -> None:
    dest = _destination(tmp_path, ["20240501", "20240502"], side=6)

    with warnings_are_errors():
        cube = dest.to_dataarray("tmin")

    for name in PATCHY:
        assert name in cube.coords, name


# --- every read path, and both assembly paths -------------------------------------------------


def test_a_dataset_and_a_point_series_read_too(tmp_path) -> None:
    """`to_dataset` and `extract_points` reach the join by different routes, so neither
    inherits the fix from `to_dataarray`."""
    store = Store.create(
        tmp_path / "dest", region="us", resolution="800m", geometry=mapping(_area(6))
    )
    for index, element in enumerate(("tmin", "tmax")):
        _write(store, "20240501", element=element, index=index, side=6, **VERSIONED)
        _write(store, "20240502", element=element, index=index + 10, side=6, **NO_VERSION)
    dest = pc.open(tmp_path / "dest")

    with pytest.warns(ProvenanceWarning):
        ds = dest.to_dataset(["tmin", "tmax"])
    with pytest.warns(ProvenanceWarning):
        series = dest.extract_points([(WEST + CELL / 2, NORTH - CELL / 2)], element="tmin")

    assert ds.sizes["time"] == 2
    assert "tmin_prism_release_date" not in ds.coords
    assert series.sizes["time"] == 2
    assert "prism_release_date" not in series.coords


def test_both_assembly_paths_agree(tmp_path) -> None:
    """The cube allocated once and the join it falls back to must give the same answer
    here as everywhere else — this is exactly the shape that sends it to the fallback."""
    dest = _patchy(tmp_path, dates_with=["20240501"], dates_without=["20240502"])

    with pytest.warns(ProvenanceWarning):
        assembled = dest.to_dataarray("tmin")
    with pytest.warns(ProvenanceWarning):
        joined = _joined(dest, "tmin")

    xrt.assert_identical(assembled, joined)


def test_a_long_list_of_dates_is_summarised_in_the_warning(tmp_path) -> None:
    """A year of offline fetches names 365 dates, and a warning nobody reads to the end
    says nothing — the same reasoning as the missing-date error message."""
    without = [f"202406{d:02d}" for d in range(1, 21)]
    dest = _patchy(tmp_path, dates_with=["20240501"], dates_without=without)

    with pytest.warns(ProvenanceWarning) as caught:
        dest.to_dataarray("tmin")

    message = _provenance_messages(caught)[0]
    assert "and 14 more" in message
    assert "20240620" not in message, "the whole list should not be printed"
