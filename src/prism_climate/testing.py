"""Synthetic PRISM grid packages, for testing code that consumes this library.

If you are writing something that fetches or decodes PRISM data through ``prism-climate``, you
need grids to test against. Encoding PRISM's package layout correctly is real work and it is this
library's knowledge, so it is published here rather than reinvented downstream — or, worse,
avoided by faking at a seam that can drift from the real one without anything noticing.

A PRISM grid arrives as a ``.zip`` holding a Cloud-Optimized GeoTIFF and six sidecar files: an
``.info.txt`` of ``KEY: value`` lines, a ``.stn.csv`` roster of the weather stations behind that
grid, an FGDC ``.xml``, and small ``.prj`` / ``.stx`` / ``.tif.aux.xml`` files. These builders
produce that shape:

.. code-block:: python

    from prism_climate.testing import build_grid_zip, build_dataarray

    grid = build_grid_zip(element="tmin", date="20250501", res="800m")
    grid.content   # the .zip bytes, as PRISM would serve them
    grid.filename  # "prism_tmin_us_30s_20250501.zip"

    cube = build_dataarray(element="tmin", dates=["20250501", "20250502"])

Use ``build_grid_zip`` to stand in for a download — it is what a fake transport hands back. Use
``build_dataarray`` when you consume this library's *output* rather than its input: it returns a
contract-shaped ``(time, y, x)`` array built through the real decoder, so it cannot drift from what
a real fetch produces.

**Nothing here is real PRISM data.** Every fixture is hand-built, because PRISM's terms require
acknowledgment and their redistribution stance is unsettled. The field names and shapes mirror
what live packages were probed to contain (``probes/findings.md`` §0, §3, §4): the compound
``PRISM_DATASET_TYPE`` token, ``-9999`` nodata declared in ``.tif.aux.xml``, the ``<timeperd>``
element in the FGDC ``.xml``, and ``.stn.csv`` present only on the monthly normal.

The values are arbitrary and small — a 5×4 grid with one nodata cell, so a decoder's nodata path
is always exercised. Pass ``values=`` for numbers your own assertions depend on.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

import numpy as np
import rasterio
import xarray as xr
from affine import Affine

from ._normalize import stack_time, to_dataarray
from ._package import GridPackage, parse_package

__all__ = [
    "GridZip",
    "build_grid_zip",
    "build_normals_zip",
    "build_dataarray",
    "make_cog_bytes",
    "NODATA",
]

#: The filename resolution token PRISM uses, per request-path resolution (findings §0).
_RES_TOKEN = {"4km": "25m", "800m": "30s", "400m": "15s"}


@dataclass(frozen=True)
class GridZip:
    """A synthetic grid package: the ``.zip`` bytes and the filename PRISM would serve them under.

    A small object rather than a bare tuple, so it can gain a field later without breaking every
    caller that unpacked two values.
    """

    content: bytes
    filename: str


def _token(res: str) -> str:
    if res not in _RES_TOKEN:
        raise ValueError(f"unknown resolution {res!r}: expected one of {', '.join(_RES_TOKEN)}")
    return _RES_TOKEN[res]


# PRISM CONUS grids are on a geographic (lon/lat) grid, NAD83 (EPSG:4269). A small window over
# New Mexico keeps the fixtures tiny while staying inside CONUS.
FIXTURE_CRS = "EPSG:4269"
NODATA = -9999.0

# WKT for NAD83, used verbatim in the .prj file.
_NAD83_WKT = (
    'GEOGCS["NAD83",DATUM["North_American_Datum_1983",'
    'SPHEROID["GRS 1980",6378137,298.257222101]],'
    'PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]]'
)


def make_cog_bytes(
    values: np.ndarray,
    *,
    west: float = -109.0,
    north: float = 37.0,
    cellsize: float = 0.04166667,
    nodata: float = NODATA,
) -> bytes:
    """Write a tiny single-band COG-shaped GeoTIFF and return its bytes.

    ``values`` is a 2-D ``float32`` array; any cell equal to ``nodata`` is written as the raster's
    declared nodata so the decoder can map it to ``NaN`` by reading the value (never hardcoding it).
    """
    array = np.asarray(values, dtype="float32")
    height, width = array.shape
    # north-up transform: origin at (west, north), y decreasing. Built with @ to avoid rasterio's
    # from_origin PendingDeprecationWarning on the * matmul operator.
    transform = Affine.translation(west, north) @ Affine.scale(cellsize, -cellsize)
    profile = {
        "driver": "GTiff",
        "dtype": "float32",
        "width": width,
        "height": height,
        "count": 1,
        "crs": FIXTURE_CRS,
        "transform": transform,
        "nodata": nodata,
        "tiled": True,
        "blockxsize": 16,
        "blockysize": 16,
        "compress": "deflate",
    }
    with rasterio.MemoryFile() as memfile:
        with memfile.open(**profile) as dst:
            dst.write(array, 1)
        # rasterio is untyped here, so the read is Any; it is bytes.
        return cast(bytes, memfile.read())


def _info_txt(fields: dict[str, str]) -> str:
    return "".join(f"{key}: {value}\n" for key, value in fields.items())


def _stn_csv(rows: int = 3) -> str:
    header = (
        "PRISM station list\n"
        "Station, Name, Longitude, Latitude, Elevation(m), Network, station_id\n"
    )
    body = "".join(
        f"ST{i:02d}, STATION {i}, -108.{i:02d}, 36.{i:02d}, {1000 + i}, AGRIMET, {i}\n"
        for i in range(1, rows + 1)
    )
    return header + body


def _fgdc_xml(*, units: str, timeperd: str | None = None) -> str:
    period = (
        f"<timeperd><timeinfo><rngdates><begdate>{timeperd[:4]}0101</begdate>"
        f"<enddate>{timeperd[5:]}1231</enddate></rngdates></timeinfo></timeperd>"
        if timeperd
        else ""
    )
    return (
        '<?xml version="1.0"?><metadata>'
        f"<idinfo>{period}</idinfo>"
        f"<eainfo><detailed><attr><attrlabl>Band 1</attrlabl>"
        f"<attrunit>{units}</attrunit></attr></detailed></eainfo>"
        "</metadata>"
    )


def _aux_xml(nodata: float = NODATA) -> str:
    return (
        '<PAMDataset><PAMRasterBand band="1">'
        f"<NoDataValue>{nodata}</NoDataValue></PAMRasterBand></PAMDataset>"
    )


def build_grid_zip(
    *,
    element: str = "tmin",
    region: str = "us",
    res: str = "800m",
    date: str = "20250501",
    values: np.ndarray | None = None,
    dataset_type: str = "an91/r2112",
    units: str = "Degrees C",
    west: float = -109.0,
    north: float = 37.0,
    cellsize: float = 0.04166667,
    nodata: float = NODATA,
    extra_info: dict[str, str] | None = None,
) -> GridZip:
    """Build a synthetic time-series grid package — the seven-file shape PRISM serves.

    ``res`` is the resolution as the rest of this library says it (``"800m"``, ``"4km"``), not the
    token PRISM puts in filenames; the token is derived. The default grid is 5×4 with one nodata
    cell, so a decoder's nodata path is always exercised.
    """
    if values is None:
        values = np.array(
            [
                [10.0, 11.0, 12.0, 13.0],
                [14.0, 15.0, 16.0, 17.0],
                [18.0, 19.0, 20.0, 21.0],
                [22.0, 23.0, nodata, 25.0],
                [26.0, 27.0, 28.0, 29.0],
            ],
            dtype="float32",
        )
    stem = f"prism_{element}_{region}_{_token(res)}_{date}"
    info = {
        "PRISM_DATASET_TYPE": dataset_type,
        "PRISM_DATASET_VERSION": "D2",
        "PRISM_CODE_VERSION": "16.2-20250101",
        "PRISM_DATASET_CREATE_DATE": "20250502",
        "PRISM_DATASET_RELEASE_NUMBER": "8",
    }
    if extra_info:
        info.update(extra_info)
    tif = make_cog_bytes(values, west=west, north=north, cellsize=cellsize, nodata=nodata)
    members = {
        f"{stem}.tif": tif,
        f"{stem}.info.txt": _info_txt(info).encode(),
        f"{stem}.stn.csv": _stn_csv().encode(),
        f"{stem}.xml": _fgdc_xml(units=units).encode(),
        f"{stem}.prj": _NAD83_WKT.encode(),
        f"{stem}.stx": b"1 -9999 9999 0 0\n",
        f"{stem}.tif.aux.xml": _aux_xml(nodata).encode(),
    }
    return GridZip(_zip(members), f"{stem}.zip")


def build_normals_zip(
    *,
    element: str = "tmin",
    region: str = "us",
    res: str = "800m",
    period_token: str = "202005",
    timestep: str = "monthly",
    values: np.ndarray | None = None,
    dataset_type: str = "an91/r2207h, normals/9120.b",
    normals_version: str = "M5",
    normals_period: str = "1991-2020",
    units: str = "Degrees C",
) -> GridZip:
    """Build a synthetic 30-year-normal package.

    Differences from the time-series shape (findings §3): no release/grid-count fields; the period
    lives in the FGDC ``.xml`` ``<timeperd>``, not a plain ``.info.txt`` field; and ``.stn.csv`` is
    present **only** on the monthly normal (absent from daily and annual).
    """
    if values is None:
        values = np.array(
            [
                [5.0, 6.0, 7.0, 8.0],
                [9.0, 10.0, 11.0, 12.0],
                [13.0, 14.0, NODATA, 16.0],
                [17.0, 18.0, 19.0, 20.0],
                [21.0, 22.0, 23.0, 24.0],
            ],
            dtype="float32",
        )
    stem = f"prism_{element}_{region}_{_token(res)}_{period_token}_avg_30y"
    info = {
        "PRISM_DATASET_TYPE": dataset_type,
        "PRISM_DATASET_VERSION": normals_version,
        "PRISM_CODE_VERSION": "16.2-20240101",
        "PRISM_DATASET_CREATE_DATE": "20240109",
    }
    tif = make_cog_bytes(values)
    members = {
        f"{stem}.tif": tif,
        f"{stem}.info.txt": _info_txt(info).encode(),
        f"{stem}.xml": _fgdc_xml(units=units, timeperd=normals_period).encode(),
        f"{stem}.prj": _NAD83_WKT.encode(),
        f"{stem}.stx": b"1 -9999 9999 0 0\n",
        f"{stem}.tif.aux.xml": _aux_xml().encode(),
    }
    # .stn.csv only on the monthly normal (findings §3).
    if timestep == "monthly":
        members[f"{stem}.stn.csv"] = _stn_csv(rows=4).encode()
    return GridZip(_zip(members), f"{stem}.zip")


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buffer.getvalue()


def _fixture_hash(pkg: GridPackage) -> str:
    """A stand-in for the hash a real fetch records: the grid bytes and the filename together.

    The library itself hashes the ``.tif`` alone, and hashing only that here would collide — the
    synthetic raster is the same array every time, so neither the element nor the date reaches it.
    They live in the filename. Hashing both gives a value that varies on everything a real fetch
    varies on, and stays the same across runs so a test can pin it.
    """
    return hashlib.sha256(pkg.filename.encode() + pkg.tif).hexdigest()


def build_dataarray(
    *,
    element: str = "tmin",
    dates: Sequence[str] = ("20250501",),
    region: str = "us",
    res: str = "800m",
    values: np.ndarray | None = None,
    release_date: str | None = "2025-05-03",
    grid_count: int | None = 8,
    provisional_cutoff: str | None = "2026-01-31",
    fetch_datetime: datetime | None = None,
    content_sha256: str | None = None,
) -> xr.DataArray:
    """A contract-shaped ``(time, y, x)`` array, for testing code that reads this library's output.

    Built by running synthetic packages through the real decoder rather than assembling an array by
    hand, so it cannot drift from what a fetch actually produces. In particular the per-date
    provenance (release date, grid count, dataset type, content hash, fetch time) lands where the
    library puts it — as coordinates on the ``time`` axis, for one date as for many — and the
    invariant facts stay attributes.

    ``content_sha256`` is taken from the package the builder just made, so it differs by element,
    by date, and by any ``values`` you pass — the same things that make a real fetch store two
    different files. That matters because the hash is a coordinate whose *disagreement* changes
    what xarray does: two arrays that disagree on it lose it under arithmetic and refuse to merge,
    and two that agree do neither. A builder handing back matching hashes for a ``tmin`` and a
    ``tmax`` would let a downstream test pass whether or not the code under test handles the case.

    Pass ``content_sha256`` to pin one value on every date instead.
    """
    stamp = fetch_datetime or datetime(2026, 5, 2, 12, 0, tzinfo=UTC)
    grids = []
    for date in dates:
        zipped = build_grid_zip(element=element, region=region, res=res, date=date, values=values)
        pkg = parse_package(zipped.content, filename=zipped.filename)
        grids.append(
            to_dataarray(
                pkg,
                fetch_datetime=stamp,
                content_sha256=content_sha256 or _fixture_hash(pkg),
                release_date=release_date,
                grid_count=grid_count,
                provisional_cutoff=provisional_cutoff,
            )
        )
    return stack_time(grids)
