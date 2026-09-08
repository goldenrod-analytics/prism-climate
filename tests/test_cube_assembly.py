"""Assembling stored grids into a cube without duplicating the data (todo item 8).

Reading a destination decodes one grid per stored date and joins them along `time`.
The join used to keep four full copies of the data alive at the same moment -- the
list of decoded grids, a *deep* copy of each one, the array `xr.concat` allocates,
and another that a final `sortby("time")` allocates to reorder something already in
order. Peak memory came to about five times the array handed back, which is why a
destination that fits on disk did not fit in memory.

The cube is now assembled into a single array allocated once, one grid at a time.
Two grids in one destination can still be shaped differently -- fetched with
different buffers, or written while PRISM's metadata service was down, so they carry
different provenance fields -- and preallocation cannot serve those. They fall back
to the old join, so the answer never changes; only the cost does.

Most of this file is therefore a regression net: the cube that comes back must be
the one that came back before, field for field. The two tests that are new
properties rather than guards are the peak-memory ratio and the count of decoded
grids alive at once.
"""

from __future__ import annotations

import tracemalloc
import weakref
from typing import Any

import numpy as np
import pytest
import xarray as xr
import xarray.testing as xrt
from shapely.geometry import box, mapping

import prism_climate as pc
from prism_climate._normalize import stack_time, to_dataset
from prism_climate._package import parse_package
from prism_climate._store import Store
from prism_climate.testing import build_grid_zip

WEST, NORTH, CELL = -109.0, 37.0, 0.04


def _area(side: int) -> Any:
    return box(WEST, NORTH - side * CELL, WEST + side * CELL, NORTH)


def _write(
    store: Store,
    date: str,
    *,
    element: str = "tmin",
    index: int = 0,
    side: int = 4,
    values: np.ndarray | None = None,
    west: float = WEST,
    north: float = NORTH,
    release_date: str | None = "2024-05-10",
    grid_count: int | None = 8,
    provisional_cutoff: str | None = "2024-01-01",
) -> None:
    if values is None:
        values = np.arange(side * side, dtype="float32").reshape(side, side) + index
    zipped = build_grid_zip(
        element=element, date=date, res="800m", values=values, west=west, north=north, cellsize=CELL
    )
    pkg = parse_package(zipped.content, filename=zipped.filename)
    store.write(
        (element, "us", "800m", date),
        pkg,
        content_sha256=f"{index:064d}",
        release_date=release_date,
        grid_count=grid_count,
        provisional_cutoff=provisional_cutoff,
        fetch_datetime="2026-09-08T00:00:00+00:00",
        keep_station_list=False,
    )


def _destination(tmp_path, dates, *, elements=("tmin",), side: int = 4, **kwargs):
    """A destination on disk holding one synthetic grid per date and element. No network."""
    store = Store.create(
        tmp_path / "dest", region="us", resolution="800m", geometry=mapping(_area(side))
    )
    for element in elements:
        for index, date in enumerate(dates):
            _write(store, date, element=element, index=index, side=side, **kwargs)
    return pc.open(tmp_path / "dest")


def _joined(dest: Any, element: str) -> xr.DataArray:
    """The cube the old path produced: decode every stored grid, then join them.

    The oracle for every "nothing changed" test below. `stack_time` keeps its own
    contract and its own tests (`test_normalize.py`), so it stays a fair comparison
    for the assembly that replaced it here.
    """
    keys = sorted((k for k in dest._store.keys() if k[0] == element), key=lambda k: k[3])
    return stack_time([dest._decode_entry(k) for k in keys])


# --- nothing observable changes ---------------------------------------------------------------


def test_the_cube_is_identical_to_the_one_the_join_produced(tmp_path) -> None:
    """Field for field, with `assert_identical` rather than a list of checks.

    Written this way because a hand-written list of assertions is exactly what missed
    it in the prototype: values, dims, time coordinates and provenance all matched,
    and `spatial_ref` -- the coordinate carrying the CRS -- had been dropped.
    """
    dest = _destination(tmp_path, ["20240501", "20240502", "20240503"])

    xrt.assert_identical(dest.to_dataarray("tmin"), _joined(dest, "tmin"))


def test_one_date_still_promotes_its_provenance_to_a_coordinate(tmp_path) -> None:
    """The invariant the join exists to hold: where a consumer reads the release date
    must not depend on how many dates the destination happens to hold."""
    dest = _destination(tmp_path, ["20240501"])

    cube = dest.to_dataarray("tmin")

    assert "prism_release_date" in cube.coords
    assert "prism_release_date" not in cube.attrs
    assert cube.sel(time="2024-05-01").coords["prism_release_date"].item() == "2024-05-10"


def test_the_cube_comes_back_in_time_order_whatever_order_the_store_lists(tmp_path) -> None:
    dest = _destination(tmp_path, ["20240503", "20240501", "20240502"])

    times = [str(t)[:10] for t in dest.to_dataarray("tmin")["time"].values]

    assert times == ["2024-05-01", "2024-05-02", "2024-05-03"]


def test_a_dataset_of_two_variables_is_unchanged(tmp_path) -> None:
    dest = _destination(tmp_path, ["20240501", "20240502"], elements=("tmin", "tmax"))

    ds = dest.to_dataset(["tmin", "tmax"])

    assert set(ds.data_vars) == {"tmin", "tmax"}
    assert "tmin_prism_release_date" in ds.coords  # still scoped by variable name
    assert "tmax_prism_release_date" in ds.coords
    assert ds.attrs["prism_region"] == "us"  # shared facts still lifted to the Dataset
    xrt.assert_identical(ds, to_dataset([_joined(dest, "tmin"), _joined(dest, "tmax")]))


def test_cropping_and_masking_still_read_off_the_new_assembly(tmp_path) -> None:
    dest = _destination(tmp_path, ["20240501", "20240502"], side=10)
    smaller = box(WEST + CELL, NORTH - 5 * CELL, WEST + 4 * CELL, NORTH - CELL)

    cropped = dest.to_dataarray("tmin", geometry=smaller)
    masked = dest.to_dataarray("tmin", geometry=smaller, mask="outside")

    assert cropped.sizes["x"] < dest.to_dataarray("tmin").sizes["x"]
    assert cropped.attrs["units"] == "degC"  # provenance survives the crop
    assert np.isnan(masked.values).any() and np.isfinite(masked.values).any()


def test_point_extraction_still_reads_off_the_new_assembly(tmp_path) -> None:
    dest = _destination(tmp_path, ["20240501", "20240502"], side=10)

    series = dest.extract_points([(WEST + 2 * CELL, NORTH - 2 * CELL)], element="tmin")

    assert series.dims == ("time",)
    assert series.sizes["time"] == 2


def test_a_destination_without_release_metadata_still_reads(tmp_path) -> None:
    """The metadata-outage case: the grid is stored, the version fields are absent,
    and the absence must stay an absence rather than becoming an empty coordinate."""
    dest = _destination(
        tmp_path,
        ["20240501", "20240502"],
        release_date=None,
        grid_count=None,
        provisional_cutoff=None,
    )

    cube = dest.to_dataarray("tmin")

    assert "prism_release_date" not in cube.coords
    assert "prism_release_date" not in cube.attrs
    assert cube.attrs["units"] == "degC"
    xrt.assert_identical(cube, _joined(dest, "tmin"))


# --- the memory, which is the point -----------------------------------------------------------


def test_reading_a_destination_does_not_duplicate_it_in_memory(tmp_path) -> None:
    """Peak memory while reading, as a multiple of the array handed back.

    A ratio rather than a number of megabytes: the absolute figure depends on the
    machine and the grid size, and the property worth pinning is that reading costs
    the data once and not several times over. The old join peaked at about 5x.
    """
    dates = [f"202405{d:02d}" for d in range(1, 21)]
    dest = _destination(tmp_path, dates, side=350)

    tracemalloc.start()
    try:
        cube = dest.to_dataarray("tmin")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    ratio = peak / cube.nbytes
    assert ratio < 1.3, f"peak was {ratio:.1f}x the {cube.nbytes / 1e6:.1f} MB result"


def test_only_one_decoded_grid_is_alive_at_a_time(tmp_path) -> None:
    """Why the ratio above holds, rather than only that it does.

    Tracks the decoded grids with weak references, so a grid the assembly has
    finished with disappears from the count as soon as nothing holds it.
    """
    dates = [f"202405{d:02d}" for d in range(1, 9)]
    dest = _destination(tmp_path, dates)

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
        dest.to_dataarray("tmin")

    assert len(seen) == len(dates), "every stored grid should have been decoded once"
    assert most_alive == 1, f"{most_alive} decoded grids were alive at once"


# --- the fallback, for destinations preallocation cannot serve --------------------------------


def test_grids_of_different_extents_still_read(tmp_path) -> None:
    """One destination, two crop extents -- what a `buffer=` on one fetch and not the
    next leaves behind. Preallocation needs one shape, so this falls back to the join
    and must return exactly what the join returns."""
    store = Store.create(
        tmp_path / "dest", region="us", resolution="800m", geometry=mapping(_area(6))
    )
    _write(store, "20240501", index=0, side=6)
    _write(store, "20240502", index=1, side=4)  # a smaller crop of the same corner
    dest = pc.open(tmp_path / "dest")

    xrt.assert_identical(dest.to_dataarray("tmin"), _joined(dest, "tmin"))


def test_only_some_grids_carrying_release_metadata_fails_the_way_it_already_did(tmp_path) -> None:
    """A metadata outage part-way through a range, where the grids end up disagreeing
    about which provenance fields they carry.

    **This destination cannot be read today**, and that is a separate bug from the one
    this file is about. A fetch that cannot reach PRISM's metadata service stores the
    grid and leaves the version fields absent, deliberately and with a warning; a later
    fetch into the same destination while the service is up stores them. Reading the
    result then raises out of xarray's internals -- "coordinate 'prism_release_date'
    not present in all datasets" -- which names nothing a caller can act on.

    Preallocation could paper over it, and deliberately does not: what a missing
    release date should look like in a coordinate is a contract question, not a memory
    one. So this pins that the new assembly fails exactly where the old one failed,
    rather than silently returning a cube whose provenance is invented.
    """
    store = Store.create(
        tmp_path / "dest", region="us", resolution="800m", geometry=mapping(_area(4))
    )
    _write(store, "20240501", index=0)
    _write(store, "20240502", index=1, release_date=None, grid_count=None, provisional_cutoff=None)
    dest = pc.open(tmp_path / "dest")

    with pytest.raises(ValueError, match="prism_release_date"):
        dest.to_dataarray("tmin")
    with pytest.raises(ValueError, match="prism_release_date"):
        _joined(dest, "tmin")
