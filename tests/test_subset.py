"""Local spatial operations (design.md §2 `_subset`, F5).

Pure logic. Crop to a bbox at fetch time; mask against a polygon and extract points on read. The
mask test uses an IRREGULAR polygon (a triangle), not a rectangle, so cells outside the shape but
inside its bounding box come back NaN. Nearest-cell extraction never interpolates.
"""

from __future__ import annotations

import numpy as np
import pytest
from shapely.geometry import Point, Polygon

from prism_climate._normalize import to_dataarray
from prism_climate._package import parse_package
from prism_climate._subset import bbox_of, crop_bbox, extract_points, mask_geometry
from prism_climate.testing import build_grid_zip

# A 10x10 grid over a known window: west -109, north 37, 0.1° cells. Cell centres are therefore
# x = -108.95, -108.85, ... and y = 36.95, 36.85, ... (north-up). Values are 0..99 so every cell
# is unique and a nearest-cell hit is unambiguous.
WEST, NORTH, CELL = -109.0, 37.0, 0.1


def _grid() -> object:
    values = np.arange(100, dtype="float32").reshape(10, 10)
    zipped = build_grid_zip(
        element="tmax", date="20250501", values=values, west=WEST, north=NORTH, cellsize=CELL
    )
    pkg = parse_package(zipped.content, filename=zipped.filename)
    from datetime import UTC, datetime

    return to_dataarray(
        pkg,
        fetch_datetime=datetime(2026, 5, 2, tzinfo=UTC),
        content_sha256="a" * 64,
        release_date="2025-05-03",
        grid_count=8,
        provisional_cutoff="2026-01-31",
    )


# --- bbox_of --------------------------------------------------------------------------------


def test_bbox_of_unions_geometries() -> None:
    a = Polygon([(-109, 36), (-108, 36), (-108, 37), (-109, 37)])
    b = Polygon([(-107, 35), (-106, 35), (-106, 36), (-107, 36)])
    assert bbox_of([a, b]) == pytest.approx((-109.0, 35.0, -106.0, 37.0))


def test_bbox_of_point_with_buffer() -> None:
    # a bare point has a zero-area box; a buffer gives it real extent so it is not lost.
    box = bbox_of(Point(-108.5, 36.5), buffer=0.05)
    assert box == pytest.approx((-108.55, 36.45, -108.45, 36.55))


def test_bbox_of_no_buffer_is_tight() -> None:
    box = bbox_of(Polygon([(-109, 36), (-108, 36), (-108, 37), (-109, 37)]))
    assert box == pytest.approx((-109.0, 36.0, -108.0, 37.0))


# --- crop_bbox ------------------------------------------------------------------------------


def test_crop_bbox_clips_to_window() -> None:
    da = _grid()
    # crop to the north-west quarter. The box sits between cell centres (not on cell edges) so the
    # five NW cells in each axis are unambiguous — a box exactly on an edge would pick up the
    # touching neighbour.
    cropped = crop_bbox(da, (-108.98, 36.52, -108.52, 36.98))
    assert cropped.sizes["x"] == 5
    assert cropped.sizes["y"] == 5
    assert cropped.rio.crs == da.rio.crs


def test_crop_preserves_provenance_attrs() -> None:
    da = _grid()
    cropped = crop_bbox(da, (-109.0, 36.5, -108.5, 37.0))
    assert cropped.attrs["prism_element"] == "tmax"
    assert cropped.attrs["units"] == "degC"
    # both names for the day definition survive, not just the prefixed one
    assert cropped.attrs["prism_day_definition"] == da.attrs["prism_day_definition"]
    assert cropped.attrs["day_definition"] == da.attrs["day_definition"]


# --- mask_geometry --------------------------------------------------------------------------


def test_mask_outside_uses_polygon_boundary_not_bbox() -> None:
    da = _grid()
    # a triangle covering the lower-left half of the grid — an irregular shape, not a rectangle.
    triangle = Polygon([(-109, 34.9), (-107.9, 34.9), (-109, 37.1)])
    masked = mask_geometry(da, triangle, mode="outside")
    # some cells inside the triangle's bbox but outside the triangle itself are now NaN...
    assert np.isnan(masked.values).any()
    # ...and some cells survive (the triangle is non-empty over the grid).
    assert np.isfinite(masked.values).any()
    assert masked.sizes == da.sizes  # a mask fills with NaN; it never shrinks the grid


def test_mask_inside_cuts_a_hole() -> None:
    da = _grid()
    hole = Polygon([(-108.6, 36.4), (-108.2, 36.4), (-108.2, 36.8), (-108.6, 36.8)])
    outside = mask_geometry(da, hole, mode="outside")
    inside = mask_geometry(da, hole, mode="inside")
    # the two modes are complementary: a cell kept by one is dropped by the other.
    kept_out = np.isfinite(outside.values)
    kept_in = np.isfinite(inside.values)
    assert not (kept_out & kept_in).any()
    assert kept_out.any() and kept_in.any()


def test_mask_preserves_attrs() -> None:
    da = _grid()
    triangle = Polygon([(-109, 34.9), (-107.9, 34.9), (-109, 37.1)])
    masked = mask_geometry(da, triangle, mode="outside")
    assert masked.attrs["prism_element"] == "tmax"
    assert masked.attrs["prism_day_definition"] == da.attrs["prism_day_definition"]
    assert masked.attrs["day_definition"] == da.attrs["day_definition"]


# --- extract_points -------------------------------------------------------------------------


def test_extract_points_nearest_cell_exact_value() -> None:
    da = _grid()
    # a point very near the centre of the top-left cell (value 0 at x=-108.95, y=36.95).
    result = extract_points(da, [(-108.94, 36.94)])
    assert result.sizes == {"time": 1, "point": 1}
    assert result.values[0, 0] == 0.0  # the exact cell value, never an interpolation


def test_extract_single_point_reduces_to_time() -> None:
    da = _grid()
    result = extract_points(da, [(-108.5, 36.5)], single=True)
    assert result.dims == ("time",)


def test_extract_points_accepts_shapely_and_tuples() -> None:
    da = _grid()
    from_tuple = extract_points(da, [(-108.94, 36.94)])
    from_point = extract_points(da, [Point(-108.94, 36.94)])
    assert from_tuple.values[0, 0] == from_point.values[0, 0]


def test_extract_points_records_requested_and_cell_coords() -> None:
    da = _grid()
    result = extract_points(da, [(-108.94, 36.94)], ids=["A"])
    assert list(result["point"].values) == ["A"]
    assert "requested_lon" in result.coords and "requested_lat" in result.coords
    assert "cell_x" in result.coords and "cell_y" in result.coords
    # the snapped cell centre is inspectable.
    assert result["cell_x"].values[0] == pytest.approx(-108.95)
    assert result["cell_y"].values[0] == pytest.approx(36.95)


def test_point_off_grid_is_nan_and_flagged() -> None:
    da = _grid()
    # one point on-grid, one far to the east of the window (off the grid).
    result = extract_points(da, [(-108.5, 36.5), (-100.0, 36.5)], ids=["on", "off"])
    assert np.isfinite(result.values[0, 0])
    assert np.isnan(result.values[0, 1])
    assert "off" in result.attrs["points_outside_grid"]
    assert "on" not in result.attrs["points_outside_grid"]


def test_extract_points_crs_transform() -> None:
    da = _grid()  # grid CRS is EPSG:4269 (NAD83 lon/lat)
    # Web Mercator coords for roughly the top-left cell centre; the transform must handle it.
    import pyproj

    tx = pyproj.Transformer.from_crs("EPSG:4269", "EPSG:3857", always_xy=True)
    mx, my = tx.transform(-108.94, 36.94)
    result = extract_points(da, [(mx, my)], crs="EPSG:3857")
    assert result.values[0, 0] == 0.0  # same top-left cell, reached via a different CRS
