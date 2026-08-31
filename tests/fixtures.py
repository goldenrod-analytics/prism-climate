"""Build synthetic PRISM grid packages for the offline test suite.

**No real PRISM data is ever committed** (the fixtures rule, requirements §10). PRISM's terms
require acknowledgment and their redistribution stance is unsettled, so every fixture here is
hand-built: a tiny COG written with rasterio plus ``.info.txt`` / ``.stn.csv`` / ``.xml`` /
``.prj`` / ``.stx`` / ``.tif.aux.xml`` files, zipped in PRISM's package shape.

The field names and shapes mirror what the probes read from live packages (probes/findings.md
§0, §3, §4) so the parser and decoder are exercised against the real structure — the compound
``PRISM_DATASET_TYPE`` token, ``-9999`` nodata declared in ``.tif.aux.xml``, the ``<timeperd>``
element in the FGDC ``.xml``, and ``.stn.csv`` present only on the monthly normal.
"""

from __future__ import annotations

import io
import zipfile

import numpy as np
import rasterio
from affine import Affine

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
        return memfile.read()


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
    res_token: str = "30s",
    date: str = "20250501",
    values: np.ndarray | None = None,
    dataset_type: str = "an91/r2112",
    units: str = "Degrees C",
    west: float = -109.0,
    north: float = 37.0,
    cellsize: float = 0.04166667,
    nodata: float = NODATA,
    extra_info: dict[str, str] | None = None,
) -> tuple[bytes, str]:
    """Build a synthetic time-series grid package. Returns ``(zip_bytes, filename)``.

    The default grid is 5×4 with one nodata cell, so the decoder's nodata→NaN path is always
    exercised. The seven-file package matches the live shape (findings §0).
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
    stem = f"prism_{element}_{region}_{res_token}_{date}"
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
    return _zip(members), f"{stem}.zip"


def build_normals_zip(
    *,
    element: str = "tmin",
    region: str = "us",
    res_token: str = "30s",
    period_token: str = "202005",
    timestep: str = "monthly",
    values: np.ndarray | None = None,
    dataset_type: str = "an91/r2207h, normals/9120.b",
    normals_version: str = "M5",
    normals_period: str = "1991-2020",
    units: str = "Degrees C",
) -> tuple[bytes, str]:
    """Build a synthetic 30-year-normal package. Returns ``(zip_bytes, filename)``.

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
    stem = f"prism_{element}_{region}_{res_token}_{period_token}_avg_30y"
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
    return _zip(members), f"{stem}.zip"


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buffer.getvalue()
