"""Unzip and parse a PRISM grid package (design.md §2 `_package`).

Pure logic: turns the downloaded ``.zip`` bytes into a parsed, in-memory ``GridPackage``. It leaves
the COG bytes encoded — turning them into an array is ``_normalize``'s job. It reads
``PRISM_DATASET_TYPE`` verbatim (a compound token, not an ``AN``/``LT`` enum — findings §0), keeps
every ancillary file as provenance (F7), and raises ``MalformedPackage`` when the ``.tif`` or its
metadata files are missing.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass

from ._errors import MalformedPackage


@dataclass(frozen=True)
class StationRow:
    """One row of a ``.stn.csv`` station list. Values kept verbatim as PRISM writes them."""

    station: str
    name: str
    longitude: str
    latitude: str
    elevation_m: str
    network: str
    station_id: str


@dataclass(frozen=True)
class GridPackage:
    """A parsed grid package: the raw COG bytes plus the metadata read from the sidecar files."""

    tif: bytes  # the COG raster, still encoded
    info: dict[str, str]  # .info.txt KEY: value lines, values verbatim
    stations: list[StationRow] | None  # .stn.csv rows, or None when absent (daily/annual normals)
    fgdc_xml: str  # .xml — carries units and the normals period
    filename: str  # the package filename (resolution token, date token)
    ancillary: dict[str, bytes]  # .prj, .stx, .tif.aux.xml, kept as provenance
    raw_members: dict[str, bytes]  # every original file, by basename — the faithful record on disk


def parse_package(zip_bytes: bytes, *, filename: str) -> GridPackage:
    """Parse a grid-package ``.zip`` into a ``GridPackage``.

    Raises ``MalformedPackage`` if the archive is not a valid zip, or is missing its ``.tif`` or
    its ``.info.txt`` / ``.xml`` metadata.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        raise MalformedPackage(f"{filename}: not a valid zip archive") from exc

    members: dict[str, bytes] = {}
    with archive:
        for name in archive.namelist():
            if name.endswith("/"):
                continue
            members[name.rsplit("/", 1)[-1]] = archive.read(name)
    return build_from_members(members, filename=filename)


def build_from_members(members: dict[str, bytes], *, filename: str) -> GridPackage:
    """Build a ``GridPackage`` from a ``basename -> bytes`` mapping.

    Shared by ``parse_package`` (members from a zip) and the store (members read back as loose files
    from disk), so a stored grid decodes exactly as a freshly fetched one does.
    """
    tif: bytes | None = None
    info_text: str | None = None
    fgdc_xml: str | None = None
    stn_text: str | None = None
    ancillary: dict[str, bytes] = {}

    for base, data in members.items():
        if base.endswith(".tif.aux.xml"):
            ancillary[base] = data
        elif base.endswith(".tif"):
            tif = data
        elif base.endswith(".info.txt"):
            info_text = data.decode("utf-8", errors="replace")
        elif base.endswith(".stn.csv"):
            stn_text = data.decode("utf-8", errors="replace")
        elif base.endswith(".xml"):
            fgdc_xml = data.decode("utf-8", errors="replace")
        else:
            ancillary[base] = data  # .prj, .stx, and anything else — kept as provenance

    missing = [
        label
        for label, value in (("`.tif`", tif), ("`.info.txt`", info_text), ("`.xml`", fgdc_xml))
        if value is None
    ]
    if missing:
        raise MalformedPackage(f"{filename}: grid package is missing {', '.join(missing)}")

    assert (
        tif is not None and info_text is not None and fgdc_xml is not None
    )  # for the type checker
    return GridPackage(
        tif=tif,
        info=_parse_info(info_text),
        stations=_parse_stations(stn_text) if stn_text is not None else None,
        fgdc_xml=fgdc_xml,
        filename=filename,
        ancillary=ancillary,
        raw_members=dict(members),
    )


def _parse_info(text: str) -> dict[str, str]:
    """Parse ``.info.txt`` ``KEY: value`` lines, keeping each value verbatim.

    Split on the first ``:`` only, so a compound value with its own delimiters
    (``an91/r2207h, normals/9120.b``) survives intact.
    """
    info: dict[str, str] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        info[key.strip()] = value.strip()
    return info


def _parse_stations(text: str) -> list[StationRow]:
    """Parse ``.stn.csv``: line 1 is a description, line 2 the header, then data rows."""
    lines = [line for line in text.splitlines() if line.strip()]
    rows: list[StationRow] = []
    for line in lines[2:]:  # skip the description sentence and the header
        fields = [field.strip() for field in line.split(",")]
        if len(fields) < 7:
            continue
        rows.append(
            StationRow(
                station=fields[0],
                name=fields[1],
                longitude=fields[2],
                latitude=fields[3],
                elevation_m=fields[4],
                network=fields[5],
                station_id=fields[6],
            )
        )
    return rows
