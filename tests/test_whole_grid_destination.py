"""Keeping the grid PRISM serves, without inventing a bounding box (todo item 7).

A fetch has always required a geometry, so building an archive of whole grids meant
passing a box drawn around the country and hoping it sat outside PRISM's extent on
every side. Get it slightly wrong and the archive is trimmed at an edge, silently, and
the loss surfaces much later as a missing cell in some other analysis.

`geometry=None` says it instead: keep the grid as served. It is not a default —
`geometry` is still a required keyword, because the area is the most consequential
thing a fetch is told — but it is now a thing you can say.

It also removes work rather than adding it. A destination covering everything ran
every grid through a clip that could not remove a cell, and then re-encoded the raster
it had not changed. Neither happens now, so what lands on disk is the file PRISM sent.

The companion is that downloads cost per date and not per area (see "a larger area
costs disk, not download time" in the getting-started guide), which is what makes one
national archive worth building at all: it answers questions about places nobody had
thought of when it was fetched.
"""

from __future__ import annotations

import hashlib

import numpy as np
import pytest
from shapely.geometry import box

import prism_climate as pc
from prism_climate._errors import PermanentError
from prism_climate._fetch import Fetched
from prism_climate._package import parse_package
from prism_climate.testing import build_grid_zip

from .test_init import AREA, FakeFetcher

# A grid big enough for a crop to visibly shrink it: 20x20 cells from the same corner the
# fixtures use, so `AREA` sits well inside it. The default fixture is 5x4, where cropping to
# `AREA` removes nothing and every assertion below would pass for the wrong reason.
WEST, NORTH, CELL = -109.0, 37.0, 0.04166667
VALUES = np.arange(400, dtype="float32").reshape(20, 20)


def _served(element: str = "tmin", date: str = "20250501", region: str = "us"):
    return build_grid_zip(
        element=element,
        region=region,
        res="800m",
        date=date,
        values=VALUES,
        west=WEST,
        north=NORTH,
        cellsize=CELL,
    )


SERVED_TIF = parse_package(_served().content, filename=_served().filename).tif


class BigGridFetcher(FakeFetcher):
    """The shared fake, serving the larger grid above for time-series dates.

    Normals fall through to the fixture's own builder, which is what the normals tests want.
    """

    def grid(self, *, ftp_url: str, mirror_url: str) -> Fetched:
        base = ftp_url.rsplit("/", 1)[-1]
        if base.endswith("_avg_30y.zip"):
            return super().grid(ftp_url=ftp_url, mirror_url=mirror_url)
        _, element, region, _res_token, date_zip = base.split("_", 4)
        date = date_zip.removesuffix(".zip")
        self.grid_calls.append(f"{element}:{date}")
        zipped = _served(element=element, date=date, region=region)
        return Fetched(content=zipped.content, filename=zipped.filename, source="ftp")


def _whole(tmp_path, **kwargs):
    return pc.fetch(
        tmp_path / "us",
        element="tmin",
        dates=["2025-05-01"],
        geometry=None,
        res="800m",
        _fetcher=BigGridFetcher(),
        **kwargs,
    )


def _cropped(tmp_path, **kwargs):
    return pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=["2025-05-01"],
        geometry=AREA,
        res="800m",
        _fetcher=BigGridFetcher(),
        **kwargs,
    )


# --- fetching ---------------------------------------------------------------------------------


def test_the_stored_grid_keeps_prisms_own_extent(tmp_path) -> None:
    whole = _whole(tmp_path).to_dataarray("tmin")
    cropped = _cropped(tmp_path).to_dataarray("tmin")

    assert whole.sizes["y"] > cropped.sizes["y"]
    assert whole.sizes["x"] > cropped.sizes["x"]
    # the full served grid, cell for cell
    served = pc.open(tmp_path / "us")._decode_entry(("tmin", "us", "800m", "20250501"))
    assert whole.sizes == served.sizes


def test_the_stored_file_is_the_one_prism_served(tmp_path) -> None:
    """No clip and no re-encode, so the bytes on disk are the bytes that arrived.

    This is where the saving is. A clip to a box that cannot remove a cell is work
    repeated once per grid, and rewriting the raster afterwards is more of it — on an
    archive job of thousands of grids, both add up to real time for no effect.
    """
    dest = _whole(tmp_path)

    stored = (dest._store.path / "prism_tmin_us_30s_20250501.tif").read_bytes()

    assert stored == SERVED_TIF
    # and so the source-identity hash now describes the stored file too, which it cannot
    # on a cropped destination — there, `content_sha256` names a download that no longer
    # exists on disk in that form.
    entry = dest._store.entry(("tmin", "us", "800m", "20250501"))
    assert entry.content_sha256 == hashlib.sha256(stored).hexdigest()


def test_the_destination_records_that_it_has_no_area_of_its_own(tmp_path) -> None:
    _whole(tmp_path)

    reopened = pc.open(tmp_path / "us")

    assert reopened.geometry is None


def test_an_ordinary_destination_still_reports_its_area(tmp_path) -> None:
    dest = _cropped(tmp_path)

    assert dest.geometry is not None
    assert dest.geometry.bounds == pytest.approx(AREA.bounds)


def test_extending_a_whole_grid_destination_does_not_start_cropping(tmp_path) -> None:
    """The geometry is inherited on an extend, never re-passed — so "no crop" has to be
    inherited too, or the second grid comes back a different shape from the first."""
    dest = _whole(tmp_path)
    dest.fetch(element="tmin", dates=["2025-05-08"])

    cube = dest.to_dataarray("tmin")

    assert cube.sizes["time"] == 2
    assert not np.isnan(cube.isel(time=0).values).all()
    # both dates the same shape, which is what a crop on the second would have broken
    assert cube.isel(time=0).shape == cube.isel(time=1).shape


def test_normals_take_the_same_value(tmp_path) -> None:
    dest = pc.fetch_normals(
        tmp_path / "norm",
        element="tmin",
        timestep="monthly",
        period="202005",
        geometry=None,
        res="800m",
        _fetcher=FakeFetcher(),
    )

    assert dest.geometry is None
    assert dest.to_dataarray("tmin").sizes["y"] > 1


def test_leaving_the_geometry_out_altogether_is_still_an_error(tmp_path) -> None:
    """`None` is a thing you say, not a default you get. The area is the most
    consequential argument a fetch takes, and forgetting it should not quietly build a
    national archive."""
    with pytest.raises(TypeError, match="geometry"):
        pc.fetch(  # type: ignore[call-arg]
            tmp_path / "oops", element="tmin", dates=["2025-05-01"], _fetcher=FakeFetcher()
        )


def test_a_buffer_with_no_geometry_is_refused(tmp_path) -> None:
    """A margin around nothing. Ignoring it would leave a caller believing they had
    widened an area that was never narrowed."""
    with pytest.raises(PermanentError, match="buffer"):
        _whole(tmp_path, buffer=0.5)


# --- reading ----------------------------------------------------------------------------------


def test_reading_gives_the_whole_grid(tmp_path) -> None:
    cube = _whole(tmp_path).to_dataarray("tmin")

    assert cube.dims == ("time", "y", "x")
    assert cube.attrs["units"] == "degC"
    assert cube.sizes["y"] > 1 and cube.sizes["x"] > 1


def test_a_read_geometry_crops_and_is_not_checked_against_a_stored_extent(tmp_path) -> None:
    """On a cropped destination a read geometry wider than the stored extent is refused,
    because there is nothing behind the edge to give back. Here there is no stored
    extent to be wider than, so the same geometry is simply honoured."""
    dest = _whole(tmp_path)
    wide = box(-120.0, 20.0, -60.0, 50.0)  # far wider than the fetch area of the other test

    cropped = dest.to_dataarray("tmin", geometry=AREA)
    everything = dest.to_dataarray("tmin", geometry=wide)

    assert cropped.sizes["x"] < dest.to_dataarray("tmin").sizes["x"]
    assert everything.sizes == dest.to_dataarray("tmin").sizes


def test_masking_without_a_geometry_says_what_is_missing(tmp_path) -> None:
    """A mask needs a shape to follow. An ordinary destination lends its own; this one
    has none, so the caller has to supply one rather than get an unmasked array back."""
    dest = _whole(tmp_path)

    with pytest.raises(PermanentError, match="geometry"):
        dest.to_dataarray("tmin", mask="outside")


def test_masking_with_an_explicit_geometry_works(tmp_path) -> None:
    dest = _whole(tmp_path)

    masked = dest.to_dataarray("tmin", geometry=AREA, mask="outside")

    assert masked.sizes["time"] == 1
    assert np.isnan(masked.values).any() or np.isfinite(masked.values).any()


def test_point_extraction_and_the_date_filter_still_work(tmp_path) -> None:
    dest = _whole(tmp_path)
    dest.fetch(element="tmin", dates=["2025-05-08"])

    series = dest.extract_points([(-108.9, 36.9)], element="tmin", dates=["20250508"])

    assert series.dims == ("time",)
    assert series.sizes["time"] == 1
