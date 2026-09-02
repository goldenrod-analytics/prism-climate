"""The destination directory and its manifest (design.md §2 `_store`, §5).

A user-managed directory of cropped grids plus one ``manifest.json``. Reading from the store touches
no network. A grid written then read comes back identical; the manifest round-trips its geometry and
per-grid provenance; staleness is decided from the release date, never by re-downloading.
"""

from __future__ import annotations

import pytest
from shapely.geometry import Polygon, mapping

from prism_climate._package import parse_package
from prism_climate._store import Store, is_provisional, is_stale
from prism_climate.testing import build_grid_zip

GEOM = Polygon([(-109, 36), (-108, 36), (-108, 37), (-109, 37)])


def _pkg(**kwargs):
    zipped = build_grid_zip(**kwargs)
    return parse_package(zipped.content, filename=zipped.filename)


def _store(path) -> Store:
    return Store.create(path, region="us", resolution="800m", geometry=mapping(GEOM))


def _write(store: Store, pkg, *, date="20250501", **entry):
    key = ("tmin", "us", "800m", date)
    defaults = dict(
        content_sha256="f" * 64,
        release_date="2025-05-03",
        grid_count=8,
        provisional_cutoff="2026-01-31",
    )
    defaults.update(entry)
    store.write(key, pkg, **defaults)
    return key


def test_write_then_read_round_trips(tmp_path) -> None:
    store = _store(tmp_path)
    pkg = _pkg(element="tmin", date="20250501")
    key = _write(store, pkg)
    got = store.read(key)
    assert got.tif == pkg.tif
    assert got.info["PRISM_DATASET_TYPE"] == pkg.info["PRISM_DATASET_TYPE"]
    assert got.stations is not None and len(got.stations) == len(pkg.stations)
    assert set(got.ancillary) == set(pkg.ancillary)


def test_has_reports_presence(tmp_path) -> None:
    store = _store(tmp_path)
    key = ("tmin", "us", "800m", "20250501")
    assert not store.has(key)
    _write(store, _pkg(element="tmin", date="20250501"))
    assert store.has(key)


def test_write_stores_the_cropped_tif(tmp_path) -> None:
    # the store persists whatever bytes are in pkg.tif (the orchestration puts the cropped COG
    # there); the sidecars are kept verbatim.
    store = _store(tmp_path)
    pkg = _pkg(element="tmin", date="20250501")
    from dataclasses import replace

    cropped = replace(pkg, tif=b"II*\x00CROPPED-COG-BYTES")
    key = _write(store, cropped)
    assert store.read(key).tif == b"II*\x00CROPPED-COG-BYTES"


def test_manifest_round_trips_geometry_and_provenance(tmp_path) -> None:
    store = _store(tmp_path)
    _write(store, _pkg(element="tmin", date="20250501"), content_sha256="1" * 64, grid_count=7)
    reopened = Store.open(tmp_path)  # a fresh handle from disk — no session state
    assert reopened.geometry.equals(GEOM)
    assert reopened.region == "us"
    assert reopened.resolution == "800m"
    entry = reopened.entry(("tmin", "us", "800m", "20250501"))
    assert entry.content_sha256 == "1" * 64
    assert entry.release_date == "2025-05-03"
    assert entry.grid_count == 7
    assert entry.provisional_cutoff == "2026-01-31"
    assert entry.dataset_type == "an91/r2112"  # derived from the package, stored verbatim


def test_read_touches_no_network(tmp_path) -> None:
    # Store has no transport at all — reading is disk-only by construction. Guard it explicitly.
    store = _store(tmp_path)
    key = _write(store, _pkg(element="tmin", date="20250501"))
    assert not hasattr(store, "_transport")
    assert store.read(key).tif  # a real read, purely from disk


def test_remove_deletes_files_and_entries(tmp_path) -> None:
    store = _store(tmp_path)
    _write(store, _pkg(element="tmin", date="20250501"), date="20250501")
    _write(store, _pkg(element="tmin", date="20250508"), date="20250508")
    removed = store.remove(dates=["20250501"])
    assert removed == [("tmin", "us", "800m", "20250501")]
    assert not store.has(("tmin", "us", "800m", "20250501"))
    assert store.has(("tmin", "us", "800m", "20250508"))
    # the removed grid's files are gone from disk.
    assert not list(tmp_path.glob("prism_tmin_us_30s_20250501*"))


def test_is_stale_compares_release_dates(tmp_path) -> None:
    assert is_stale("2025-05-03", "2025-05-10") is True  # live advanced → stale
    assert is_stale("2025-05-03", "2025-05-03") is False  # unchanged → fresh
    assert is_stale("2025-05-03", None) is False  # nothing to compare → not stale


def test_is_provisional_from_grid_count(tmp_path) -> None:
    assert is_provisional(7, "daily") is True  # below the daily max of 8 → provisional
    assert is_provisional(8, "daily") is False  # at the max → stable
    assert is_provisional(7, "monthly") is False  # monthly maxes at 7


def test_is_provisional_reports_unknown_as_unknown() -> None:
    """The defect: a count of None means the metadata service was unreachable at
    fetch, so stability is *unknown*. Returning False reported that as settled,
    which is the same answer a genuinely stable grid gets — and a consumer
    deciding whether a day may still be revised would skip it."""
    assert is_provisional(None, "daily") is None
    assert is_provisional(None, "monthly") is None


@pytest.mark.parametrize(
    ("count", "timestep", "expected"),
    [
        (1, "daily", True),
        (7, "daily", True),
        (8, "daily", False),
        (6, "monthly", True),
        (7, "monthly", False),
    ],
)
def test_is_provisional_known_counts_are_unchanged(
    count: int, timestep: str, expected: bool
) -> None:
    """The return type changed; the answers did not. The maximum is per timestep
    (8 daily, 7 monthly), read from the table rather than assumed."""
    assert is_provisional(count, timestep) is expected


def test_is_provisional_names_an_unknown_timestep() -> None:
    """The `.get(timestep, 8)` default could never fire — `_timestep_of` only
    produces "daily" or "monthly" — so it silently answered for a timestep it
    knew nothing about. Removing it leaves a bare KeyError, which says nothing
    about what the caller did wrong, and this helper is reachable from outside
    the package."""
    with pytest.raises(ValueError, match="unknown timestep"):
        is_provisional(8, "weekly")

    try:
        is_provisional(8, "weekly")
    except ValueError as exc:
        assert "weekly" in str(exc)  # what was given
        assert "daily" in str(exc) and "monthly" in str(exc)  # and what is valid
