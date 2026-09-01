"""The user's journey, offline — the getting-started guide as one integration test.

Where `test_init.py` checks each method in isolation, this walks the guide's public-API sequence the
way a user actually types it: dashed dates, element lists, chained calls, reopen/remove/destroy. It
asserts shapes, attributes, and behaviour (not live values — those are the live guide probe's job,
`probes/probe_getting_started_smoke.py`). Its purpose is to catch bugs that hide in the seam between
the public API and a real workflow — the kind the guide surfaced (a `remove` that ignored dashed
dates, a fetch that took only one variable). Runs offline against synthetic fixtures.
"""

from __future__ import annotations

import numpy as np
import pytest
from shapely.geometry import Polygon, box

import prism_climate as pc

from .test_init import FakeFetcher

# An area covering the synthetic fixture grid (west -109, north 37), and an irregular polygon
# inside it for masking — the user forms, not internal tokens.
AREA = box(-109.0, 36.79, -108.83, 37.0)
OUTLINE = Polygon([(-109.0, 36.79), (-108.9, 36.79), (-109.0, 37.0)])  # a triangle over part of it


def test_walkthrough_happy_path(tmp_path) -> None:
    fake = FakeFetcher()
    dest = tmp_path / "nm"

    # --- Fetch a grid ----------------------------------------------------------------------
    nm = pc.fetch(dest, element="tmin", dates="2024-05-01", geometry=AREA, res="4km", _fetcher=fake)
    assert isinstance(nm, pc.Destination)

    # --- Load grids as xarray --------------------------------------------------------------
    da = nm.to_dataarray("tmin")
    assert da.dims == ("time", "y", "x")
    assert da.attrs["units"] == "degC"
    for attr in (
        "prism_element",
        "prism_region",
        "prism_resolution",
        "prism_day_definition",
        "prism_climate_version",
    ):
        assert da.attrs.get(attr) not in (None, ""), attr

    # Per-date provenance rides the time axis, for one date as for many, so a
    # consumer reads it the same way whatever it asked for.
    for coord in ("prism_release_date", "prism_grid_count", "prism_dataset_type", "content_sha256"):
        assert coord in da.coords, coord
        assert da.sel(time=da["time"].values[0]).coords[coord].item() not in (None, ""), coord

    # --- Masking to a boundary (passing a geometry crops to its bbox, then masks) ----------
    masked = nm.to_dataarray("tmin", geometry=OUTLINE, mask="outside")
    assert masked.dims == ("time", "y", "x")
    assert masked.attrs["prism_element"] == "tmin"  # provenance survives the mask
    assert np.isfinite(masked.values).sum() >= 1  # data inside the outline remains

    # --- Several variables (user form: element list, one call) -----------------------------
    nm.fetch(element=["tmin", "tmax"], dates="2024-05-01")  # tmin present, tmax new
    ds = nm.to_dataset(["tmin", "tmax"])
    assert set(ds.data_vars) == {"tmin", "tmax"}

    # --- Extract a point time series -------------------------------------------------------
    pts = nm.extract_points([(-108.95, 36.95), (-108.9, 36.9)], element="tmin", ids=["A", "B"])
    assert pts.dims == ("time", "point")
    one = nm.extract_points([(-108.95, 36.95)], element="tmin", ids=["A"])
    assert one.dims == ("time",)  # a single point reduces to (time,)

    # --- Version status: offline, and the provisional filter -------------------------------
    info = nm.release_info()  # no _fetcher network needed — reads the manifest
    assert {r.element for r in info} == {"tmin", "tmax"}
    assert all(r.grid_count == 8 and r.provisional is False for r in info)
    assert [r for r in info if r.provisional] == []  # the guide's filter form

    # --- 30-year normals: a separate destination -------------------------------------------
    normals_dir = tmp_path / "nm-normals"
    norm = pc.fetch_normals(
        normals_dir,
        element="tmin",
        timestep="monthly",
        period="202001",
        geometry=AREA,
        res="4km",
        _fetcher=FakeFetcher(),
    )
    jan = norm.to_dataarray("tmin")
    assert jan.attrs["prism_normals_period"] == "1991-2020"
    assert "prism_release_date" not in jan.attrs

    # --- Reopen, extend, prune (dashed dates, as the guide shows) --------------------------
    reopened = pc.open(dest)
    assert reopened.geometry.equals(AREA)
    removed = reopened.remove(dates=["2024-05-01"], elements=["tmin"])  # dashed — must match
    assert removed == [("tmin", "us", "4km", "20240501")]
    reopened.destroy()
    assert not dest.exists()


def test_walkthrough_check_updates_finds_stale(tmp_path) -> None:
    # the "which grids need refreshing?" step — check_updates pings and reports re-released grids.
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates="2024-05-01", geometry=AREA, _fetcher=FakeFetcher()
    )  # stored release_date 2025-05-03

    class Advanced(FakeFetcher):
        def metadata(self, url: str) -> str:
            element = url.split("/releaseDate/")[1].split("?")[0].split("/")[2]
            return f"2024-05-01 2025-05-20 {element} 8 https://x\n"  # newer than stored

        def grid(self, **k):
            raise AssertionError("check_updates must not download a grid")

    dest._fetcher = Advanced()
    assert dest.check_updates(element="tmin") == [("tmin", "us", "800m", "20240501")]


def test_walkthrough_refetch_warnings(tmp_path) -> None:
    # the two re-fetch warnings the guide describes.
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates="2024-05-01", geometry=AREA, _fetcher=fake
    )
    # replace=False, everything already present -> AlreadyPresentWarning
    with pytest.warns(pc.AlreadyPresentWarning):
        dest.fetch(element="tmin", dates="2024-05-01")

    # replace=True swapping a different vintage -> ReplaceWarning
    class Newer(FakeFetcher):
        def metadata(self, url: str) -> str:
            parts = url.split("/releaseDate/")[1].split("?")[0].split("/")
            element = parts[2]
            if len(parts) >= 5 and parts[3] != parts[4]:
                return f"2026-01-31 2026-07-31 {element} 8 https://x\n"
            d = parts[3]
            return f"{d[:4]}-{d[4:6]}-{d[6:8]} 2025-05-20 {element} 8 https://x"  # advanced

    dest._fetcher = Newer()
    with pytest.warns(pc.ReplaceWarning):
        dest.fetch(element="tmin", dates="2024-05-01", replace=True)
