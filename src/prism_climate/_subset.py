"""Local spatial operations (design.md §2 `_subset`, F5).

Pure logic, no network, no re-fetch. Two moments: cropping a decoded grid to the destination
extent as it is fetched (``bbox_of`` + ``crop_bbox``), and masking or extracting on read
(``mask_geometry``, ``extract_points``). Nothing here aggregates, interpolates, or reprojects
beyond exposing the CRS. Provenance attributes are copied through every operation explicitly,
because xarray drops attributes under many operations.

Note on the buffer: ``bbox_of``'s ``buffer`` is an absolute distance in the geometry's own CRS
units. ``None`` means no buffer at this pure layer; the public ``fetch`` computes half a grid cell
from the resolution and passes it explicitly, so the "half a cell" default lives with the code that
knows the cell size.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal, TypeAlias, cast

import numpy as np
import numpy.typing as npt
import rioxarray  # noqa: F401  (registers the .rio accessor)
import xarray as xr
from pyproj import Transformer
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

MaskMode: TypeAlias = Literal["outside", "inside"] | None
GeometryInput: TypeAlias = BaseGeometry | Sequence[BaseGeometry]
PointInput: TypeAlias = tuple[float, float] | Point

Bbox: TypeAlias = tuple[float, float, float, float]


def bbox_of(geometry: GeometryInput, *, buffer: float | None = None) -> Bbox:
    """Union the input geometry and return its bounding box, optionally grown by ``buffer``.

    Accepts a single shapely geometry or a sequence of them (a point is a degenerate polygon, so it
    needs no special case). ``buffer`` is an absolute distance in the geometry's CRS units.
    """
    geom = _as_single_geometry(geometry)
    minx, miny, maxx, maxy = geom.bounds
    pad = buffer or 0.0
    return (minx - pad, miny - pad, maxx + pad, maxy + pad)


def crop_bbox(da: xr.DataArray, bbox: Bbox) -> xr.DataArray:
    """Crop a decoded grid to ``bbox`` (minx, miny, maxx, maxy). Runs at fetch time."""
    minx, miny, maxx, maxy = bbox
    cropped = cast(xr.DataArray, da.rio.clip_box(minx=minx, miny=miny, maxx=maxx, maxy=maxy))
    cropped.attrs = dict(da.attrs)  # provenance survives the crop
    return cropped


def mask_geometry(da: xr.DataArray, geometry: BaseGeometry, *, mode: MaskMode) -> xr.DataArray:
    """Set cells outside (or inside) ``geometry`` to ``NaN`` on read.

    ``mode="outside"`` keeps the geometry and NaNs everything else, so the result follows the
    polygon's own boundary rather than its bounding box. ``mode="inside"`` cuts a hole. A raster is
    always rectangular, so a mask fills cells with ``NaN``; it never shrinks the grid.
    """
    if mode is None:
        return da.copy()
    masked = cast(
        xr.DataArray,
        da.rio.write_nodata(np.nan).rio.clip(
            [geometry], da.rio.crs, drop=False, invert=(mode == "inside")
        ),
    )
    masked.attrs = dict(da.attrs)  # provenance survives the mask
    return masked


def extract_points(
    da: xr.DataArray,
    points: Sequence[PointInput],
    *,
    ids: Sequence[str] | None = None,
    crs: str = "EPSG:4326",
    single: bool = False,
) -> xr.DataArray:
    """Extract a nearest-cell series at one or more points → ``(time, point)``.

    Nearest cell, never interpolated — interpolation would invent a value PRISM never modeled. Adds
    the two things that otherwise go silently wrong: the CRS transform (points default to lon/lat,
    ``EPSG:4326``) and flagging points that fall off the grid (their value is ``NaN``, but so is
    ocean, so the ids are named in an attribute rather than merged with real missing data). The
    result carries both the requested coordinates and the actual cell centres, so the snap is
    inspectable. ``single=True`` reduces a lone point to ``(time,)`` (the contract shape, §3).
    """
    coords = [_point_xy(p) for p in points]
    if not coords:
        raise ValueError("extract_points needs at least one point")
    req_x = np.array([c[0] for c in coords], dtype="float64")
    req_y = np.array([c[1] for c in coords], dtype="float64")

    grid_crs = da.rio.crs
    transformer = Transformer.from_crs(crs, grid_crs, always_xy=True)
    gx, gy = transformer.transform(req_x, req_y)
    gx = np.atleast_1d(gx)
    gy = np.atleast_1d(gy)

    labels: list[str] = (
        [str(i) for i in ids] if ids is not None else [str(i) for i in range(len(coords))]
    )
    if len(labels) != len(coords):
        raise ValueError("ids must have the same length as points")

    px = xr.DataArray(gx, dims="point")
    py = xr.DataArray(gy, dims="point")
    sampled = da.sel(x=px, y=py, method="nearest")

    cell_x = np.atleast_1d(sampled["x"].values).astype("float64")
    cell_y = np.atleast_1d(sampled["y"].values).astype("float64")

    outside = _outside_grid(da, gx, gy)
    if outside.any():
        sampled = sampled.where(xr.DataArray(~outside, dims="point"))

    sampled = sampled.drop_vars(["x", "y"], errors="ignore")
    sampled = sampled.assign_coords(
        point=("point", np.array(labels, dtype=object)),
        requested_lon=("point", req_x),
        requested_lat=("point", req_y),
        cell_x=("point", cell_x),
        cell_y=("point", cell_y),
    )
    sampled.attrs = dict(da.attrs)  # provenance survives the extraction
    sampled.attrs["points_outside_grid"] = [labels[i] for i in range(len(labels)) if outside[i]]

    if single:
        if len(coords) != 1:
            raise ValueError("single=True requires exactly one point")
        sampled = sampled.isel(point=0)
    return sampled


# --- internals ------------------------------------------------------------------------------


def _as_single_geometry(geometry: GeometryInput) -> BaseGeometry:
    if isinstance(geometry, BaseGeometry):
        return geometry
    geoms: list[BaseGeometry] = list(geometry)
    if not geoms:
        raise ValueError("geometry is empty")
    return unary_union(geoms)


def _point_xy(point: PointInput) -> tuple[float, float]:
    p: Any = point  # a shapely Point (has .x/.y) or an (x, y) pair
    if hasattr(p, "x") and hasattr(p, "y"):
        return (float(p.x), float(p.y))
    x, y = p
    return (float(x), float(y))


def _outside_grid(
    da: xr.DataArray, gx: npt.NDArray[np.float64], gy: npt.NDArray[np.float64]
) -> npt.NDArray[np.bool_]:
    """A boolean per point: True where it falls outside the grid's cell-edge extent."""
    x = da["x"].values
    y = da["y"].values
    res_x = abs(float(x[1] - x[0])) if x.size > 1 else 0.0
    res_y = abs(float(y[1] - y[0])) if y.size > 1 else 0.0
    # float() closes off the Any that xarray's .values hands back, so the comparisons below are
    # array-against-scalar and the result is typed as the boolean array it is.
    xmin, xmax = float(x.min()) - res_x / 2, float(x.max()) + res_x / 2
    ymin, ymax = float(y.min()) - res_y / 2, float(y.max()) + res_y / 2
    return (gx < xmin) | (gx > xmax) | (gy < ymin) | (gy > ymax)
