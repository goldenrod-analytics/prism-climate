"""The destination directory and its manifest (design.md §2 `_store`, §5).

A user-managed directory of cropped grids plus one ``manifest.json`` — not a mandatory cache. Over
FTP a miss costs latency, not the ability to fetch a grid today, so the store is an ordinary
convenience: no eviction, no size limits, no index (those are deferred, docs/todo.md). But which
grid *vintage* it serves still changes a user's numbers, so staleness is decided from the release
date, never by re-downloading, and reading from the store touches no network.

Each grid is stored as its loose files (the cropped ``.tif`` plus the ancillary files kept as
provenance, F7); the manifest records what the filenames cannot. The lookup key is
``(element, region, resolution, date)`` — a grid's ``dataset_type`` cannot be known before it is
fetched, so it is a field in the entry rather than part of the key (it is stored verbatim either
way, requirements §5).
"""

from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from shapely.geometry import mapping, shape
from shapely.geometry.base import BaseGeometry

from ._package import GridPackage, build_from_members

#: (element, region, resolution, date).
GridKey = tuple[str, str, str, str]


def _is_grid_raster(name: str) -> bool:
    """The COG itself, as opposed to its GDAL sidecar ``.tif.aux.xml``."""
    return name.endswith(".tif")


_MANIFEST_NAME = "manifest.json"
#: The grid count a stable grid reaches, per timestep (§2). Daily maxes at 8, monthly at 7; annual
#: follows the monthly progression.
_MAX_GRID_COUNT = {"daily": 8, "monthly": 7}


@dataclass
class ManifestEntry:
    dataset_type: str  # PRISM_DATASET_TYPE, verbatim
    content_sha256: str  # hash of the FULL downloaded .tif (before cropping) — provenance
    release_date: str | None
    grid_count: int | None
    provisional_cutoff: str | None  # the cutoff when fetched — keeps the flag re-evaluable (§3)
    stem: str  # the package filename stem; the grid's files are <stem>.*
    files: list[str] = field(default_factory=list)  # the package member names that were stored
    fetch_datetime: str | None = None  # UTC ISO 8601, when the client retrieved it (§3)
    #: Members held gzipped on disk, as `<name>.gz`. The `.tif` never is: a COG is already
    #: compressed, and a stored grid stays openable in a GIS straight out of the directory.
    compressed: list[str] = field(default_factory=list)
    #: Members deliberately not stored, at the caller's request. Absence recorded as a choice,
    #: so a later reader can tell it from damage — a listed file that is gone stays a hard error.
    declined: list[str] = field(default_factory=list)
    #: sha256 of each stored member as it went in, *uncompressed*, so the value survives a change
    #: of compression setting. Distinct from `content_sha256`, which identifies the source
    #: download and cannot be recomputed from the stored crop.
    hashes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class IntegrityIssue:
    """One stored file that no longer matches what was written."""

    key: GridKey
    filename: str  # the package member name
    problem: str  # "missing" (gone from disk) or "changed" (present, different bytes)


class Store:
    """A destination directory on disk. ``open`` reads its manifest; ``create`` starts a new one."""

    def __init__(
        self,
        path: str | Path,
        *,
        region: str,
        resolution: str,
        geometry: dict[str, Any] | None,
        entries: dict[GridKey, ManifestEntry],
        kind: str = "time_series",
    ) -> None:
        self.path = Path(path)
        self.region = region
        self.resolution = resolution
        self.kind = kind  # "time_series" or "normals" — a destination holds one, never both
        self._geometry = geometry
        self._entries = entries

    # --- lifecycle --------------------------------------------------------------------------

    @classmethod
    def create(
        cls,
        path: str | Path,
        *,
        region: str,
        resolution: str,
        geometry: dict[str, Any] | None,
        kind: str = "time_series",
    ) -> Store:
        """Initialise a new destination directory with one extent, fixed here (F5)."""
        p = Path(path)
        p.mkdir(parents=True, exist_ok=True)
        store = cls(
            p, region=region, resolution=resolution, geometry=geometry, entries={}, kind=kind
        )
        store._save()
        return store

    @classmethod
    def open(cls, path: str | Path) -> Store:
        """Read the manifest of an existing destination directory. Touches no network."""
        p = Path(path)
        manifest = json.loads((p / _MANIFEST_NAME).read_text(encoding="utf-8"))
        entries = {
            _key_from_list(item["key"]): ManifestEntry(
                dataset_type=item["dataset_type"],
                content_sha256=item["content_sha256"],
                release_date=item["release_date"],
                grid_count=item["grid_count"],
                provisional_cutoff=item["provisional_cutoff"],
                stem=item["stem"],
                files=item["files"],
                fetch_datetime=item.get("fetch_datetime"),
                # `.get`, not `[...]`: a destination written before these existed must still open.
                compressed=item.get("compressed", []),
                declined=item.get("declined", []),
                hashes=item.get("hashes", {}),
            )
            for item in manifest["entries"]
        }
        return cls(
            p,
            region=manifest["region"],
            resolution=manifest["resolution"],
            geometry=manifest["geometry"],
            entries=entries,
            kind=manifest.get("kind", "time_series"),
        )

    # --- reads ------------------------------------------------------------------------------

    @property
    def geometry(self) -> BaseGeometry | None:
        """The area this destination covers, or ``None`` when it keeps the grid as PRISM serves it.

        ``None`` is not "unknown". It records that the fetch was told to keep the whole grid, so
        there is no extent to crop to, to check a read against, or to lend to a mask.
        """
        if self._geometry is None:
            return None
        return shape(self._geometry)

    def has(self, key: GridKey) -> bool:
        return key in self._entries

    def keys(self) -> list[GridKey]:
        """Every stored grid key."""
        return list(self._entries)

    def entry(self, key: GridKey) -> ManifestEntry:
        return self._entries[key]

    def read(self, key: GridKey) -> GridPackage:
        """Read a stored grid back into a ``GridPackage`` — the cropped ``.tif`` and its ancillary
        files. Disk only; never a network call.

        A member the manifest lists but disk does not have is a hard error, unchanged. That is what
        keeps a store somebody pruned distinguishable from one that lost files to a bad copy; a
        member declined at fetch is simply not listed.
        """
        entry = self._entries[key]
        members = {name: self._read_member(entry, name) for name in entry.files}
        return build_from_members(members, filename=f"{entry.stem}.zip")

    def verify(self, key: GridKey | None = None) -> list[IntegrityIssue]:
        """Re-read the stored files and report what no longer matches. Never a network call.

        ``content_sha256`` identifies the *source download*, so it can never be checked against
        what is on disk — a truncated or corrupted file still matches it. These hashes describe the
        stored bytes, which is what a long-lived destination needs in order to check itself.
        """
        issues: list[IntegrityIssue] = []
        for entry_key in [key] if key is not None else self.keys():
            entry = self._entries[entry_key]
            for name, expected in entry.hashes.items():
                if not self._member_path(entry, name).exists():
                    issues.append(IntegrityIssue(entry_key, name, "missing"))
                elif hashlib.sha256(self._read_member(entry, name)).hexdigest() != expected:
                    issues.append(IntegrityIssue(entry_key, name, "changed"))
        return issues

    def _member_path(self, entry: ManifestEntry, name: str) -> Path:
        return self.path / (f"{name}.gz" if name in entry.compressed else name)

    def _read_member(self, entry: ManifestEntry, name: str) -> bytes:
        data = self._member_path(entry, name).read_bytes()
        return gzip.decompress(data) if name in entry.compressed else data

    # --- writes -----------------------------------------------------------------------------

    def write(
        self,
        key: GridKey,
        pkg: GridPackage,
        *,
        content_sha256: str,
        release_date: str | None = None,
        grid_count: int | None = None,
        provisional_cutoff: str | None = None,
        fetch_datetime: str | None = None,
        keep_station_list: bool = True,
    ) -> None:
        """Persist a (cropped) grid package and record its provenance in the manifest.

        ``pkg.tif`` becomes the grid's ``.tif`` (the orchestration puts the cropped COG there);
        every other member is written verbatim. ``content_sha256`` is the hash of the
        *full downloaded* ``.tif`` — a source-identity claim, not recomputable from the stored crop.

        Members are stored **gzipped**, except the ``.tif``: a COG is already compressed, so
        gzipping it buys nothing, and it would stop the stored grid opening directly in a GIS. The
        roster is the member that matters — about 1.6 MB unpacked and 2.6x smaller compressed
        (findings §6).

        ``keep_station_list=False`` declines the roster outright. It is the only member both large
        and droppable: ``.tif``, ``.info.txt`` and ``.xml`` are required by the parser, and the
        three small sidecars are under 1 KB together. The choice is recorded in the manifest, so
        absence stays distinguishable from damage.
        """
        stem = pkg.filename.removesuffix(".zip")
        written: list[str] = []
        compressed: list[str] = []
        declined: list[str] = []
        hashes: dict[str, str] = {}

        for name, data in pkg.raw_members.items():
            if name.endswith(".stn.csv") and not keep_station_list:
                declined.append(name)
                continue
            if _is_grid_raster(name):
                data = pkg.tif  # store the cropped raster, not the full-CONUS one
                (self.path / name).write_bytes(data)
            else:
                compressed.append(name)
                (self.path / f"{name}.gz").write_bytes(gzip.compress(data))
            written.append(name)
            # the *uncompressed* bytes, so the value survives a change of compression setting
            hashes[name] = hashlib.sha256(data).hexdigest()

        self._entries[key] = ManifestEntry(
            dataset_type=pkg.info.get("PRISM_DATASET_TYPE", ""),
            content_sha256=content_sha256,
            release_date=release_date,
            grid_count=grid_count,
            provisional_cutoff=provisional_cutoff,
            stem=stem,
            files=written,
            fetch_datetime=fetch_datetime,
            compressed=compressed,
            declined=declined,
            hashes=hashes,
        )
        self._save()

    def remove(
        self, *, dates: list[str] | None = None, elements: list[str] | None = None
    ) -> list[GridKey]:
        """Remove stored grids by date and/or element. Returns the keys removed."""
        removed: list[GridKey] = []
        for key in list(self._entries):
            element, _region, _res, date = key
            if dates is not None and date not in dates:
                continue
            if elements is not None and element not in elements:
                continue
            entry = self._entries.pop(key)
            for name in entry.files:
                self._member_path(entry, name).unlink(missing_ok=True)
            removed.append(key)
        if removed:
            self._save()
        return removed

    # --- internals --------------------------------------------------------------------------

    def _save(self) -> None:
        manifest = {
            "region": self.region,
            "resolution": self.resolution,
            "kind": self.kind,
            "geometry": self._geometry,
            "entries": [
                {"key": list(key), **asdict(entry)} for key, entry in self._entries.items()
            ],
        }
        (self.path / _MANIFEST_NAME).write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def is_stale(stored_release_date: str | None, live_release_date: str | None) -> bool:
    """A stored grid is stale when the live release date has advanced past the stored one.

    Freshness is the release date, not the grid count: a matured grid can still be re-released by a
    bulk reprocess (§2). With nothing live to compare against, a grid is treated as fresh.
    """
    if live_release_date is None or stored_release_date is None:
        return False
    return live_release_date != stored_release_date


def is_provisional(grid_count: int | None, timestep: str) -> bool | None:
    """Is this grid still on PRISM's revision climb? ``None`` when that is not known.

    A grid is provisional while its grid count is below the maximum for its timestep
    (8 daily / 7 monthly, §2). The count is ``None`` when PRISM's metadata service could not be
    reached at fetch, which means *unknown* — so that is what comes back, matching
    ``ReleaseInfo.provisional``. Returning ``False`` there would report an unknown grid as
    settled, and a consumer deciding whether a day may still be revised would skip it.

    Callers testing for stability must therefore write ``is_provisional(...) is False`` rather
    than ``not is_provisional(...)``: ``not None`` is ``True``, which would put the conflation
    straight back.
    """
    if timestep not in _MAX_GRID_COUNT:
        raise ValueError(
            f"unknown timestep {timestep!r}: expected one of "
            f"{', '.join(sorted(_MAX_GRID_COUNT))} (annual grids follow the monthly progression)"
        )
    if grid_count is None:
        return None
    return grid_count < _MAX_GRID_COUNT[timestep]


def _key_from_list(items: list[str]) -> GridKey:
    element, region, resolution, date = items
    return (element, region, resolution, date)


# re-exported for callers building a manifest geometry from a shapely object.
__all__ = ["Store", "ManifestEntry", "GridKey", "is_stale", "is_provisional", "mapping"]
