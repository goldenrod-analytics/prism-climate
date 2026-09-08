"""Decode a grid package to the data contract (design.md §2 `_normalize`, §3).

Pure logic, no network. Opens the COG with ``rioxarray`` so CRS, coordinates, and the nodata value
all come from the raster itself (nodata is read, never hardcoded — findings §0), sets ``units`` from
the per-element map (never inferred — an unmapped element raises), and stamps every provenance
attribute the contract requires (requirements §3). The output shape is ``(time, y, x)``.

Per-date provenance (release date, grid count, dataset type, content hash, fetch time) is stored as
scalar attributes on a single decoded grid, as the contract describes. When ``stack_time`` combines
several dates, those same fields are promoted to ``time``-indexed coordinates — a scalar attribute
cannot hold a value that differs per date — while the invariant facts (element, units, region,
resolution, day definition, package version) stay attributes.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version
from typing import Any, cast

import numpy as np
import rioxarray  # noqa: F401  (registers the .rio accessor)
import xarray as xr
from rasterio.io import MemoryFile

from ._errors import PrismClimateError, UnknownElement, UnknownResolution
from ._package import GridPackage

DAY_DEFINITION = "24h ending 1200Z on the labeled date"

#: The **core** of the data contract: what a consumer must read to interpret the numbers at all.
#:
#: These are generic facts about temperature data, not facts about PRISM — a cube from any source
#: would have to supply them, and a consumer reads them by name. `units` because a degree-day sum
#: computed on °F is a different number; the day definition because a sum accumulated under a
#: 12Z-ending day and one accumulated under local midnight are different numbers too, and nothing
#: in the array distinguishes them. The time axis is the third, and is structural rather than an
#: attribute.
#:
#: Everything else this library stamps is **source-specific provenance**: it travels with the data
#: and is carried into a consumer's own output, but the consumer never interprets it. That split is
#: what lets the same consumer take a cube from somewhere else — a `daymet_*`-stamped array would
#: carry different provenance and the same core.
#:
#: **The day definition is stamped under two names, and both are required.** `day_definition` is
#: the one a consumer should read: a consumer that takes temperatures from more than one source
#: cannot put a PRISM-shaped name in its own contract without making every other source a special
#: case. `prism_day_definition` is the older name and is not going away — removing it would break
#: callers for no gain, and both come from the same constant a few lines above, so they can never
#: disagree. Requiring both here costs nothing at runtime and keeps the neutral name enforced
#: rather than incidental.
#:
#: Added 2026-09-08, asked for by a downstream consumer that had been reading either name and
#: carrying a fallback branch for arrays that stamped only the prefixed one.
CONTRACT_CORE = ("units", "day_definition", "prism_day_definition")

#: Units per element, CF spelling — set explicitly, never inferred (requirements §2, §3).
UNITS = {
    "ppt": "mm",
    "tmin": "degC",
    "tmax": "degC",
    "tmean": "degC",
    "tdmean": "degC",
    "vpdmin": "hPa",
    "vpdmax": "hPa",
    "soltotal": "MJ m-2 day-1",
    "solclear": "MJ m-2 day-1",
    "solslope": "MJ m-2 day-1",
    "soltrans": "1",  # dimensionless (mean effective cloud transmittance, 0–1)
}

#: Filename resolution token → the request-path resolution (findings §0).
_TOKEN_RESOLUTION = {"25m": "4km", "30s": "800m", "15s": "400m"}

# Provenance that varies per date; promoted to time coordinates when grids are stacked.
_PER_DATE_ATTRS = (
    "prism_release_date",
    "prism_grid_count",
    "prism_provisional_cutoff",
    "prism_dataset_type",
    "content_sha256",
    "fetch_datetime",
)
# Facts shared by every variable on the same grid; lifted to the Dataset in to_dataset.
# fetch_datetime is deliberately NOT here: it varies per grid (each is retrieved at its own time),
# so it travels with the per-date provenance above, not as a single Dataset-level attribute.
_SHARED_ATTRS = (
    "prism_region",
    "prism_resolution",
    "day_definition",
    "prism_day_definition",
    "prism_climate_version",
)


def to_dataarray(
    pkg: GridPackage,
    *,
    fetch_datetime: datetime,
    content_sha256: str,
    release_date: str | None = None,
    grid_count: int | None = None,
    provisional_cutoff: str | None = None,
) -> xr.DataArray:
    """Decode one grid package to a contract-shaped ``(time, y, x)`` ``DataArray``.

    Whether the package is a time-series grid or a 30-year normal is read from the filename
    (the ``_avg_30y`` suffix and ``/normals/`` marker, findings §3), which selects the provenance
    variant. The version metadata (``release_date``, ``grid_count``, ``provisional_cutoff``) applies
    to time-series grids; a normal ignores it and records its period and vintage instead.
    """
    meta = _parse_filename(pkg.filename)
    element = meta["element"]
    if element not in UNITS:
        raise UnknownElement(
            f"no unit is defined for element {element!r}; refusing to guess (requirements §2)"
        )

    da = _open_cog(pkg.tif)
    da = _add_time(da, meta["date_token"])
    da.name = element

    attrs: dict[str, Any] = {
        "units": UNITS[element],
        "prism_element": element,
        "prism_region": meta["region"],
        "prism_resolution": meta["resolution"],
        "prism_dataset_type": pkg.info.get("PRISM_DATASET_TYPE", ""),
        "day_definition": DAY_DEFINITION,
        "prism_day_definition": DAY_DEFINITION,
        "fetch_datetime": _iso(fetch_datetime),
        "content_sha256": content_sha256,
        "prism_climate_version": _package_version(),
    }
    if meta["is_normal"]:
        attrs["prism_normals_period"] = _read_period(pkg.fgdc_xml)
        attrs["prism_normals_version"] = pkg.info.get("PRISM_DATASET_VERSION", "")
    else:
        attrs["prism_release_date"] = release_date
        if grid_count is not None:
            attrs["prism_grid_count"] = grid_count
        attrs["prism_provisional_cutoff"] = provisional_cutoff

    da.attrs = {k: v for k, v in attrs.items() if v is not None}
    _require_contract(da)
    return da


def stack_time(grids: Sequence[xr.DataArray]) -> xr.DataArray:
    """Concatenate single grids into a ``(time, y, x)`` cube, sorted by time.

    Invariant provenance (element, units, region, resolution, day definition, version) stays an
    attribute. Provenance that varies per date is promoted to a ``time``-indexed coordinate, so no
    per-date value is lost to a scalar-attribute collision.

    **Promotion happens for one grid as well as many.** A single date could hold its per-date
    provenance in a scalar attribute without collision, but then where a consumer reads
    ``prism_release_date`` would depend on how many dates it happened to ask for -- and the
    uniform ``cube.sel(time=d).coords[...]`` raises ``KeyError`` on the single-date case rather
    than returning the value. That branch lands in the least-exercised path: a caller repairing
    one revised day, which is exactly when provenance matters most. A one-element coordinate is
    still a coordinate, so promoting always leaves one code path with nothing to get wrong.
    """
    if not grids:
        raise ValueError("stack_time needs at least one grid")

    prepared = []
    for da in grids:
        da = da.copy()
        coords = {
            name: ("time", np.asarray([da.attrs[name]]))
            for name in _PER_DATE_ATTRS
            if name in da.attrs
        }
        da = da.assign_coords(coords)
        da.attrs = {k: v for k, v in da.attrs.items() if k not in _PER_DATE_ATTRS}
        prepared.append(da)

    cube = xr.concat(prepared, dim="time", combine_attrs="override")
    return cube.sortby("time")


def to_dataset(grids: Sequence[xr.DataArray]) -> xr.Dataset:
    """Combine several single-variable grids into a ``Dataset``.

    Units and per-variable provenance stay on each member ``DataArray``; the facts shared by every
    variable (region, resolution, day definition, package version, fetch time) move to the
    ``Dataset`` (design.md §7).
    """
    if not grids:
        raise ValueError("to_dataset needs at least one grid")

    # Per-date provenance is a coordinate along `time`, for one date as for many. Dataset
    # coordinates are shared across variables, so two variables whose per-date provenance differs
    # would collide on merge. Scope each variable's per-date coordinates by prefixing its name —
    # nothing is lost, and a single-variable DataArray keeps the plain names. A one-date cube
    # reaches this path too, since `stack_time` promotes there as well.
    scoped = []
    for da in grids:
        rename = {c: f"{da.name}_{c}" for c in _PER_DATE_ATTRS if c in da.coords}
        scoped.append(da.rename(rename) if rename else da)

    ds = xr.Dataset({da.name: da for da in scoped})
    shared: dict[str, Any] = {}
    for name in _SHARED_ATTRS:
        values = {da.attrs.get(name) for da in grids}
        if len(values) == 1 and (only := next(iter(values))) is not None:
            shared[name] = only
            for da in ds.data_vars.values():
                da.attrs.pop(name, None)
    ds.attrs = shared
    return ds


# --- internals ------------------------------------------------------------------------------


def _open_cog(tif: bytes) -> xr.DataArray:
    """Open COG bytes, mapping the raster's own nodata to ``NaN`` (read, not hardcoded)."""
    with MemoryFile(tif) as memfile, memfile.open() as src:
        # open_rasterio's declared return is a union; a single-band COG is always a DataArray.
        da = cast(xr.DataArray, rioxarray.open_rasterio(src, masked=True))  # nodata → NaN
    da = da.squeeze("band", drop=True)  # PRISM grids are single-band
    return da.astype("float32")


def _add_time(da: xr.DataArray, date_token: str) -> xr.DataArray:
    """Add a length-1 ``time`` dimension carrying PRISM's own date label, unshifted."""
    stamp = _token_to_datetime64(date_token)
    return da.expand_dims(time=[stamp])


def _token_to_datetime64(token: str) -> np.datetime64:
    if len(token) == 8:
        return np.datetime64(f"{token[:4]}-{token[4:6]}-{token[6:8]}")
    if len(token) == 6:
        return np.datetime64(f"{token[:4]}-{token[4:6]}-01")
    if len(token) == 4:
        return np.datetime64(f"{token}-01-01")
    raise ValueError(f"cannot read a date from token {token!r}")


_FILENAME_RE = re.compile(
    r"^prism_(?P<element>[a-z]+)_(?P<region>[a-z]+)_(?P<res>\d+[a-z])_"
    r"(?P<token>\d+)(?P<normal>_avg_30y)?\.(?:tif|zip)$"
)


def _parse_filename(filename: str) -> dict[str, Any]:
    base = filename.rsplit("/", 1)[-1]
    match = _FILENAME_RE.match(base)
    if match is None:
        raise ValueError(f"{filename!r} is not a PRISM grid-package filename")
    res_token = match["res"]
    if res_token not in _TOKEN_RESOLUTION:
        raise UnknownResolution(f"unknown resolution token {res_token!r} in {filename!r}")
    return {
        "element": match["element"],
        "region": match["region"],
        "resolution": _TOKEN_RESOLUTION[res_token],
        "date_token": match["token"],
        "is_normal": match["normal"] is not None,
    }


def _read_period(fgdc_xml: str) -> str:
    """Read the 30-year period from the FGDC ``<timeperd>`` beg/end dates (findings §3)."""
    beg = re.search(r"<begdate>(\d{4})", fgdc_xml)
    end = re.search(r"<enddate>(\d{4})", fgdc_xml)
    if beg and end:
        return f"{beg.group(1)}-{end.group(1)}"
    return ""


def _require_contract(da: xr.DataArray) -> None:
    """Refuse to ship an array missing a core contract attribute (fail loudly, §6)."""
    for attr in CONTRACT_CORE:
        if not da.attrs.get(attr):
            raise PrismClimateError(
                f"decoded grid is missing the required contract attribute {attr!r}"
            )


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _package_version() -> str:
    try:
        return _dist_version("prism-climate")
    except PackageNotFoundError:
        return "0.0.0+unknown"
