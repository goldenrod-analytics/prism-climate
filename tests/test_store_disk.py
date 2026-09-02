"""What a destination holds on disk, and whether it can still vouch for it.

Three changes that share the manifest, so they are tested together and at their
seams.

**Compression.** A grid package arrives zipped and the store writes its members
out loose, so a destination holds the *uncompressed* station roster — about
1.6 MB against a `.tif` that has been cropped to a couple of counties. The
roster compresses about 2.6x (findings.md §6). The `.tif` does not: it is a COG
and is already compressed, and gzipping it would also stop a user opening the
stored grid directly in a GIS, which is a thing a destination directory is for.
So everything except the `.tif` is stored compressed.

**Declining the roster.** Compression is not enough for a long backfill, and a
consumer cannot prune afterwards: `Store.read` reads every name the manifest
lists, so a deleted file is a hard failure rather than a smaller store. That
strictness is worth keeping — it is what distinguishes a store somebody pruned
from one that lost files to a bad copy. So absence has to be a *manifest* fact,
declared at fetch, rather than a tolerated missing file.

**Integrity.** `content_sha256` hashes the full download, deliberately: it is a
source-identity claim and is not recomputable from the stored crop. The
consequence is that nothing describes the bytes actually on disk, so a truncated
or corrupted file matches its recorded hash and nothing notices. A second hash,
of each stored member, gives a long-lived destination a way to check itself.
"""

from __future__ import annotations

import gzip
import json

import pytest

import prism_climate as pc
from prism_climate._package import parse_package
from prism_climate._store import Store
from prism_climate.testing import build_grid_zip

from .test_init import AREA, FakeFetcher

KEY = ("tmin", "us", "800m", "20250501")


def _package():
    zipped = build_grid_zip(element="tmin", date="20250501", res="800m")
    return parse_package(zipped.content, filename=zipped.filename)


def _store(tmp_path, **write_kwargs):
    store = Store.create(
        tmp_path / "dest",
        region="us",
        resolution="800m",
        geometry={"type": "Point", "coordinates": [-108.9, 36.9]},
    )
    store.write(KEY, _package(), content_sha256="a" * 64, **write_kwargs)
    return store


def _manifest(store) -> dict:
    return json.loads((store.path / "manifest.json").read_text(encoding="utf-8"))


# --- compression ------------------------------------------------------------------------------


def test_a_package_round_trips_byte_for_byte(tmp_path) -> None:
    """The whole promise of compressing rather than discarding: nothing is lost."""
    pkg = _package()
    store = _store(tmp_path)

    back = store.read(KEY)

    assert back.raw_members.keys() == pkg.raw_members.keys()
    for name, data in pkg.raw_members.items():
        if name.endswith(".tif") and not name.endswith(".tif.aux.xml"):
            continue  # the store deliberately holds the cropped raster, not this one
        assert back.raw_members[name] == data, name


def test_the_ancillary_files_are_smaller_on_disk_than_in_the_package(tmp_path) -> None:
    """That compression happened, not how much. The ratio is a probe finding
    (2.6x on the roster); asserting it here would make the test fail on a
    different zlib."""
    pkg = _package()
    store = _store(tmp_path)

    stored = store.path / "prism_tmin_us_30s_20250501.stn.csv.gz"
    assert stored.exists(), sorted(p.name for p in store.path.iterdir())
    assert stored.stat().st_size < len(pkg.raw_members["prism_tmin_us_30s_20250501.stn.csv"])


def test_the_tif_is_left_uncompressed_and_openable(tmp_path) -> None:
    """A COG is already compressed, so gzipping it buys nothing — and it would
    stop a user opening the stored grid directly in a GIS, which is a thing a
    destination directory is for."""
    store = _store(tmp_path)

    tif = store.path / "prism_tmin_us_30s_20250501.tif"
    assert tif.exists()
    assert not (store.path / "prism_tmin_us_30s_20250501.tif.gz").exists()
    assert tif.read_bytes()[:2] in (b"II", b"MM")  # a real TIFF header, not a gzip one


def test_a_stored_ancillary_file_really_is_gzip(tmp_path) -> None:
    store = _store(tmp_path)

    raw = (store.path / "prism_tmin_us_30s_20250501.stn.csv.gz").read_bytes()

    assert raw[:2] == b"\x1f\x8b"  # gzip magic
    assert b"Station" in gzip.decompress(raw)


# --- declining the roster ---------------------------------------------------------------------


def test_declining_the_roster_omits_it_from_disk_and_from_the_manifest(tmp_path) -> None:
    """Both, because listing a file and not writing it is exactly the failure a
    consumer hit when pruning by hand."""
    store = _store(tmp_path, keep_station_list=False)

    assert not list(store.path.glob("*.stn.csv*"))
    entry = store.entry(KEY)
    assert not any(name.endswith(".stn.csv") for name in entry.files)
    assert "prism_tmin_us_30s_20250501.stn.csv" in entry.declined


def test_a_destination_without_rosters_still_decodes(tmp_path) -> None:
    """`GridPackage.stations` is already optional, because daily and annual
    normals ship no roster. Nothing else about the array changes."""
    store = _store(tmp_path, keep_station_list=False)

    pkg = store.read(KEY)

    assert pkg.stations is None
    assert pkg.tif and pkg.info and pkg.fgdc_xml


def test_the_manifest_records_that_the_roster_was_declined(tmp_path) -> None:
    """A later reader has to be able to tell absent-by-choice from lost."""
    store = _store(tmp_path, keep_station_list=False)

    entry = _manifest(store)["entries"][0]

    assert any(name.endswith(".stn.csv") for name in entry["declined"])


def test_the_required_members_are_never_dropped(tmp_path) -> None:
    """`build_from_members` raises without the `.tif`, `.info.txt` and `.xml`,
    and the three small sidecars are under 1 KB together and are part of what
    PRISM shipped."""
    store = _store(tmp_path, keep_station_list=False)

    names = set(store.entry(KEY).files)
    for suffix in (".tif", ".info.txt", ".xml", ".prj", ".stx", ".tif.aux.xml"):
        assert any(n.endswith(suffix) for n in names), suffix


def test_a_listed_file_missing_from_disk_is_still_a_hard_error(tmp_path) -> None:
    """The strictness has to survive. It is what keeps missing-by-choice
    distinguishable from missing-by-damage, and it is the reason this is a flag
    rather than a tolerant `read`."""
    store = _store(tmp_path)
    (store.path / "prism_tmin_us_30s_20250501.stn.csv.gz").unlink()

    with pytest.raises(FileNotFoundError):
        store.read(KEY)


# --- integrity ---------------------------------------------------------------------------------


def test_a_fresh_destination_verifies_clean(tmp_path) -> None:
    store = _store(tmp_path)

    assert store.verify() == []


def test_a_corrupted_file_is_reported(tmp_path) -> None:
    store = _store(tmp_path)
    target = store.path / "prism_tmin_us_30s_20250501.info.txt.gz"
    target.write_bytes(gzip.compress(b"PRISM_DATASET_TYPE: tampered\n"))

    issues = store.verify()

    assert [i.filename for i in issues] == ["prism_tmin_us_30s_20250501.info.txt"]
    assert issues[0].problem == "changed"


def test_a_deleted_file_is_reported_differently_from_a_changed_one(tmp_path) -> None:
    """Different problems, different fixes: one is a re-fetch, the other is a
    restore."""
    store = _store(tmp_path)
    (store.path / "prism_tmin_us_30s_20250501.xml.gz").unlink()

    issues = store.verify()

    assert [i.problem for i in issues] == ["missing"]


def test_verify_reports_every_damaged_file(tmp_path) -> None:
    store = _store(tmp_path)
    (store.path / "prism_tmin_us_30s_20250501.xml.gz").unlink()
    (store.path / "prism_tmin_us_30s_20250501.prj.gz").write_bytes(gzip.compress(b"nonsense"))

    assert len(store.verify()) == 2


def test_verify_touches_no_network(tmp_path) -> None:
    """Consistent with everything else on the read path."""
    store = _store(tmp_path)
    store.verify()  # no fetcher was ever constructed; a network call would raise here


def test_content_sha256_is_untouched_and_still_the_full_download(tmp_path) -> None:
    """The new hashes sit beside it. Conflating them would destroy the
    source-identity claim, which is not recomputable from the stored crop."""
    store = _store(tmp_path)

    assert store.entry(KEY).content_sha256 == "a" * 64
    assert "a" * 64 not in store.entry(KEY).hashes.values()


# --- where two changes meet ---------------------------------------------------------------------


def test_the_hash_covers_the_uncompressed_bytes(tmp_path) -> None:
    """The interaction that would bite quietly: hashing the compressed blob
    would make every hash change the day someone tunes compression, and every
    destination written before that fail to verify."""
    import hashlib

    pkg = _package()
    store = _store(tmp_path)

    name = "prism_tmin_us_30s_20250501.stn.csv"
    expected = hashlib.sha256(pkg.raw_members[name]).hexdigest()

    assert store.entry(KEY).hashes[name] == expected


def test_a_declined_file_has_no_phantom_hash(tmp_path) -> None:
    """A file that was never stored must not appear in the hash map, or verify
    reports a permanent failure on every run for something nobody lost."""
    store = _store(tmp_path, keep_station_list=False)

    assert not any(n.endswith(".stn.csv") for n in store.entry(KEY).hashes)
    assert store.verify() == []


# --- old destinations ----------------------------------------------------------------------------


def test_a_destination_written_before_these_fields_still_opens(tmp_path) -> None:
    """`Store.open` reads most fields with `item["..."]`, so a manifest written
    last week — with no compression, declined or hashes keys — must not fail to
    open."""
    store = _store(tmp_path)
    manifest_path = store.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest["entries"]:
        for new_field in ("compressed", "declined", "hashes"):
            entry.pop(new_field, None)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    reopened = Store.open(store.path)

    assert reopened.entry(KEY).files
    assert reopened.entry(KEY).hashes == {}


# --- through the public surface ------------------------------------------------------------------


def test_fetch_can_decline_the_roster_and_the_destination_verifies(tmp_path) -> None:
    dest = pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=["2025-05-01"],
        geometry=AREA,
        res="800m",
        keep_station_list=False,
        _fetcher=FakeFetcher(),
    )

    # the assertion that actually pins the flag: without it this passes either way
    assert not list((tmp_path / "nm").glob("*.stn.csv*"))
    assert dest.verify() == []
    assert dest.to_dataarray("tmin").attrs["prism_element"] == "tmin"


def test_destination_fetch_can_decline_the_roster_too(tmp_path) -> None:
    """The incremental path is a separate call site, and passing the flag on one
    and not the other is exactly the kind of gap that goes unnoticed."""
    dest = pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=["2025-05-01"],
        geometry=AREA,
        res="800m",
        keep_station_list=False,
        _fetcher=FakeFetcher(),
    )

    dest.fetch(element="tmin", dates=["2025-05-08"], keep_station_list=False)

    assert not list((tmp_path / "nm").glob("*.stn.csv*"))
