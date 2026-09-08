"""Pulling a point series out of a destination without building the whole cube first.

The other half of todo item 8. Assembling the cube stopped duplicating the data
(`test_cube_assembly.py`), but a point series still paid for the whole archive: the
old path joined every stored grid into one cube and then sampled a handful of cells
out of it. For a national archive read for thirty-four cells, that is gigabytes
decoded to hand back a few hundred numbers.

Sampling and joining commute, so the order can be reversed: decode one grid, take the
cells, keep the numbers, drop the grid. What survives each step is a row of floats
rather than a raster, so the cost is one grid however long the archive is.

Reversing the order is only safe if the answer does not move, which is what most of
this file checks. The two tests that are new properties rather than guards are the
peak-memory ceiling and the count of decoded grids alive at once.
"""

from __future__ import annotations

import tracemalloc
import weakref

import numpy as np
import pytest
import xarray as xr
import xarray.testing as xrt
from shapely.geometry import mapping

import prism_climate as pc
from prism_climate._errors import ElementNotStored, PermanentError
from prism_climate._store import Store
from prism_climate._subset import extract_points as extract_from_cube

from .test_cube_assembly import CELL, NORTH, WEST, _area, _destination, _joined, _write

# Cell centres of a grid written at WEST/NORTH with CELL spacing: the first cell's centre is half a
# cell in from the corner. Points are put on centres so the nearest-cell snap is unambiguous.
FIRST_X, FIRST_Y = WEST + CELL / 2, NORTH - CELL / 2
POINTS = [(FIRST_X, FIRST_Y), (FIRST_X + 2 * CELL, FIRST_Y - 2 * CELL)]
DATES = ["20240501", "20240502", "20240503"]


def _sampled_from_the_cube(dest, element, points, **kwargs):
    """The old path: join every stored grid into one cube, then sample it.

    The oracle for the "nothing moved" tests. `_subset.extract_points` is unchanged by
    this work and keeps its own tests in `test_subset.py`, so sampling a joined cube
    stays a fair comparison for sampling grid by grid.
    """
    single = len(list(points)) == 1
    return extract_from_cube(_joined(dest, element), points, single=single, **kwargs)


# --- nothing observable changes ---------------------------------------------------------------


def test_the_streamed_series_is_identical_to_the_one_sampled_from_a_cube(tmp_path) -> None:
    dest = _destination(tmp_path, DATES, side=6)

    xrt.assert_identical(
        dest.extract_points(POINTS, element="tmin"),
        _sampled_from_the_cube(dest, "tmin", POINTS),
    )


def test_one_point_reduces_to_a_time_series_and_several_keep_the_point_axis(tmp_path) -> None:
    dest = _destination(tmp_path, DATES, side=6)

    one = dest.extract_points([POINTS[0]], element="tmin")
    several = dest.extract_points(POINTS, element="tmin")

    assert one.dims == ("time",)
    assert several.dims == ("time", "point")
    assert several.sizes == {"time": len(DATES), "point": len(POINTS)}


def test_a_point_off_the_grid_is_still_named_rather_than_left_as_nan(tmp_path) -> None:
    """A cell outside the grid comes back `NaN`, and so does ocean, so the two are told
    apart by naming the point rather than by its value. That is computed per grid now,
    so the answer has to survive the join instead of being read off a finished cube.
    """
    dest = _destination(tmp_path, DATES, side=6)
    far_away = (WEST - 5.0, NORTH - 5.0)

    series = dest.extract_points([POINTS[0], far_away], element="tmin", ids=["on", "off"])

    assert series.attrs["points_outside_grid"] == ["off"]
    assert np.isnan(series.sel(point="off").values).all()
    assert np.isfinite(series.sel(point="on").values).all()


def test_ids_and_a_non_default_crs_still_apply(tmp_path) -> None:
    """Both are now applied once per grid rather than once per read, so both need
    checking on the streamed path rather than only on `_subset.extract_points`."""
    dest = _destination(tmp_path, DATES, side=6)

    labelled = dest.extract_points(POINTS, element="tmin", ids=["corner", "inland"])
    assert list(labelled.coords["point"].values) == ["corner", "inland"]

    # The same two points given in Web Mercator must land on the same cells.
    from pyproj import Transformer

    to_mercator = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
    projected = [to_mercator.transform(x, y) for x, y in POINTS]

    reprojected = dest.extract_points(projected, element="tmin", crs="EPSG:3857")
    assert np.array_equal(reprojected.values, labelled.values)


def test_a_single_date_destination_keeps_provenance_on_a_coordinate(tmp_path) -> None:
    dest = _destination(tmp_path, ["20240501"], side=6)

    series = dest.extract_points(POINTS, element="tmin")

    assert "prism_release_date" in series.coords
    assert "prism_release_date" not in series.attrs
    assert series.sel(time="2024-05-01").coords["prism_release_date"].item() == "2024-05-10"


# --- the guards, which used to be inherited from the cube path --------------------------------


def test_an_element_the_destination_does_not_hold_still_raises(tmp_path) -> None:
    """This refusal used to reach the point path only because it went through the cube
    path. It now has to be checked here, since that is no longer true."""
    dest = _destination(tmp_path, DATES, side=6)

    with pytest.raises(ElementNotStored, match="tmax"):
        dest.extract_points(POINTS, element="tmax")


def _write_at_4km(store: Store) -> None:
    from prism_climate._package import parse_package
    from prism_climate.testing import build_grid_zip

    values = np.arange(36, dtype="float32").reshape(6, 6)
    zipped = build_grid_zip(
        element="tmin",
        date="20240502",
        res="4km",
        values=values,
        west=WEST,
        north=NORTH,
        cellsize=CELL,
    )
    store.write(
        ("tmin", "us", "4km", "20240502"),
        parse_package(zipped.content, filename=zipped.filename),
        content_sha256="b" * 64,
        release_date="2024-05-10",
        grid_count=8,
        provisional_cutoff="2024-01-01",
        fetch_datetime="2026-09-08T00:00:00+00:00",
        keep_station_list=False,
    )


def test_grids_spanning_two_resolutions_are_still_refused(tmp_path) -> None:
    """The other inherited refusal: two resolutions cannot be one series, and saying so
    beats handing back a cube whose cells change size part way down the time axis."""
    store = Store.create(
        tmp_path / "dest", region="us", resolution="800m", geometry=mapping(_area(6))
    )
    _write(store, "20240501", index=0, side=6)
    _write_at_4km(store)
    dest = pc.open(tmp_path / "dest")

    with pytest.raises(PermanentError, match="resolution"):
        dest.extract_points(POINTS, element="tmin")


# --- the cost, which is the point -------------------------------------------------------------


def test_extracting_points_costs_one_grid_not_the_archive(tmp_path) -> None:
    """Peak memory against the size of a single stored grid, not against the result.

    The result is a few hundred floats, so a ratio to it says nothing. The property
    worth pinning is that the peak does not grow with the number of dates: the old path
    joined every grid into a cube before sampling it, so a point series cost the whole
    archive.

    The ceiling is several times one grid rather than one, and that is decoding rather
    than this loop: opening a stored grid holds the zip member's bytes, the masked read
    from the raster, and the float32 cast at the same moment. Measured across 10, 20 and
    40 dates the peak moved 1.81 -> 1.90 -> 2.07 MB while the archive went 4.9 -> 19.6
    MB, so what is left is a constant, not a share of the archive.
    """
    dates = [f"202405{d:02d}" for d in range(1, 31)]
    dest = _destination(tmp_path, dates, side=350)
    one_grid = 350 * 350 * 4
    archive = one_grid * len(dates)

    tracemalloc.start()
    try:
        series = dest.extract_points(POINTS, element="tmin")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert series.sizes["time"] == len(dates)
    assert peak < 6 * one_grid, f"peak {peak / 1e6:.1f} MB, one grid is {one_grid / 1e6:.1f} MB"
    assert peak < archive / 4, "the peak should not be a share of how many dates are stored"


def test_only_one_decoded_grid_is_alive_at_a_time(tmp_path) -> None:
    """Why the ceiling above holds, rather than only that it does."""
    dates = [f"202405{d:02d}" for d in range(1, 9)]
    dest = _destination(tmp_path, dates, side=6)

    seen: list[weakref.ref[xr.DataArray]] = []
    most_alive = 0
    original = type(dest)._decode_entry

    def spy(self, key):
        nonlocal most_alive
        grid = original(self, key)
        seen.append(weakref.ref(grid))
        most_alive = max(most_alive, sum(1 for ref in seen if ref() is not None))
        return grid

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(type(dest), "_decode_entry", spy)
        dest.extract_points(POINTS, element="tmin")

    assert len(seen) == len(dates), "every stored grid should have been decoded once"
    assert most_alive == 1, f"{most_alive} decoded grids were alive at once"
