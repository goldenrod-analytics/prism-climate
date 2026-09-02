"""Unzip and parse a grid package (design.md §2 `_package`).

Pure logic, against SYNTHETIC fixture packages (tests/fixtures.py) — never live PRISM data. Both
the time-series and normals shapes, the verbatim compound ``PRISM_DATASET_TYPE`` token, the
``.stn.csv``-only-on-monthly-normal rule, and the malformed-package guards.
"""

from __future__ import annotations

import zipfile

import pytest

from prism_climate._errors import MalformedPackage
from prism_climate._package import parse_package
from prism_climate.testing import build_grid_zip, build_normals_zip


def test_parse_time_series_package() -> None:
    zipped = build_grid_zip(element="tmin", date="20250501")
    pkg = parse_package(zipped.content, filename=zipped.filename)
    assert pkg.filename == zipped.filename
    assert pkg.tif  # the COG bytes are present, still encoded
    assert pkg.tif[:2] in (b"II", b"MM")  # a TIFF magic byte order marker
    assert pkg.fgdc_xml.startswith("<?xml")


def test_info_values_kept_verbatim_including_compound_dataset_type() -> None:
    # the compound token is stored as-is, not split into an AN/LT enum (findings §0).
    zipped = build_grid_zip(dataset_type="an91/r2112")
    pkg = parse_package(zipped.content, filename=zipped.filename)
    assert pkg.info["PRISM_DATASET_TYPE"] == "an91/r2112"
    assert pkg.info["PRISM_DATASET_RELEASE_NUMBER"] == "8"


def test_compound_dataset_type_with_comma_kept_verbatim() -> None:
    zipped = build_normals_zip(dataset_type="an91/r2207h, normals/9120.b")
    pkg = parse_package(zipped.content, filename=zipped.filename)
    assert pkg.info["PRISM_DATASET_TYPE"] == "an91/r2207h, normals/9120.b"


def test_stations_parsed_from_stn_csv() -> None:
    zipped = build_grid_zip()
    pkg = parse_package(zipped.content, filename=zipped.filename)
    assert pkg.stations is not None
    assert len(pkg.stations) == 3
    first = pkg.stations[0]
    assert first.station == "ST01"
    assert first.network == "AGRIMET"


def test_monthly_normal_has_stations() -> None:
    zipped = build_normals_zip(timestep="monthly")
    pkg = parse_package(zipped.content, filename=zipped.filename)
    assert pkg.stations is not None
    assert len(pkg.stations) == 4


def test_daily_normal_has_no_stations() -> None:
    # .stn.csv is present only on the monthly normal; daily and annual have none (findings §3).
    zipped = build_normals_zip(timestep="daily", period_token="20200501")
    pkg = parse_package(zipped.content, filename=zipped.filename)
    assert pkg.stations is None


def test_ancillary_files_preserved() -> None:
    # F7: keep the ancillary files as provenance rather than discarding on unpack.
    zipped = build_grid_zip()
    pkg = parse_package(zipped.content, filename=zipped.filename)
    suffixes = {name.rsplit(".", 1)[-1] for name in pkg.ancillary}
    assert "prj" in suffixes
    assert any(name.endswith(".tif.aux.xml") for name in pkg.ancillary)


def test_missing_tif_raises_malformed() -> None:
    zipped = build_grid_zip()
    stripped = _drop_member(zipped.content, ".tif")
    with pytest.raises(MalformedPackage, match=r"\.tif"):
        parse_package(stripped, filename=zipped.filename)


def test_missing_metadata_raises_malformed() -> None:
    zipped = build_grid_zip()
    stripped = _drop_member(zipped.content, ".info.txt")
    with pytest.raises(MalformedPackage, match="info"):
        parse_package(stripped, filename=zipped.filename)


def _drop_member(zip_bytes: bytes, suffix: str) -> bytes:
    import io

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            # drop the .tif without dropping the .tif.aux.xml
            if item.filename.endswith(suffix) and not (
                suffix == ".tif" and item.filename.endswith(".tif.aux.xml")
            ):
                continue
            dst.writestr(item, src.read(item.filename))
    return out.getvalue()
