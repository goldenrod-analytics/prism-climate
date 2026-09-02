"""The public API assembled end to end (design.md §2 `__init__`, §8 first milestone).

The minimal path — fetch → decode → crop → store one grid correctly — plus the read surface, all
offline: a fake fetcher serves synthetic fixture packages and canned metadata, so no call reaches
the live service. Also the resumable-skip behaviour and the HTTPS-mirror fallback wiring.
"""

from __future__ import annotations

import ftplib

import numpy as np
import pytest
from shapely.geometry import box

import prism_climate as pc
from prism_climate._fetch import Fetched
from prism_climate.testing import build_grid_zip, build_normals_zip

# A small area inside the default fixture grid extent (west -109, north 37).
AREA = box(-108.99, 36.85, -108.87, 36.98)


#: The filename token PRISM uses, back to the resolution the builders speak in.
RES_FOR_TOKEN = {"25m": "4km", "30s": "800m", "15s": "400m"}


class FakeFetcher:
    """Serves fixture grid packages and canned releaseDate metadata. Counts file fetches."""

    def __init__(self) -> None:
        self.grid_calls: list[str] = []

    def grid(self, *, ftp_url: str, mirror_url: str) -> Fetched:
        base = ftp_url.rsplit("/", 1)[-1]
        if base.endswith("_avg_30y.zip"):  # prism_<el>_<region>_<restoken>_<period>_avg_30y.zip
            _, element, region, res_token, period = base.removesuffix("_avg_30y.zip").split("_", 4)
            self.grid_calls.append(f"{element}:normal:{period}")
            zipped = build_normals_zip(
                element=element,
                region=region,
                res=RES_FOR_TOKEN[res_token],
                period_token=period,
                timestep="monthly",
            )
            return Fetched(content=zipped.content, filename=zipped.filename, source="ftp")
        _, element, region, res_token, date_zip = base.split("_", 4)
        date = date_zip.removesuffix(".zip")
        self.grid_calls.append(f"{element}:{date}")
        zipped = build_grid_zip(
            element=element, region=region, res=RES_FOR_TOKEN[res_token], date=date
        )
        return Fetched(content=zipped.content, filename=zipped.filename, source="ftp")

    def metadata(self, url: str) -> str:
        parts = url.split("/prism/data/get/releaseDate/")[1].split("?")[0].split("/")
        # us / 800m / <element> / <date> [ / <date2> ]
        element, date = parts[2], parts[3]
        if len(parts) >= 5 and parts[3] != parts[4]:  # a wide range — the provisional_boundary walk
            return (
                f"2026-01-15 2026-07-31 {element} 8 https://x\n"
                f"2026-01-31 2026-07-31 {element} 8 https://x\n"
            )
        # a single date, or a start==end range (release_info over one stored date): echo it stable,
        # with the release date the store also recorded, so a stored grid reads as not stale.
        d = f"{date[:4]}-{date[4:6]}-{date[6:8]}"
        return f"{d} 2025-05-03 {element} 8 https://x/{date}"


def test_fetch_decode_crop_store_one_grid(tmp_path) -> None:
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates="2025-05-01",
        geometry=AREA,
        res="800m",
        _fetcher=fake,
    )
    assert fake.grid_calls == ["tmin:20250501"]
    da = dest.to_dataarray("tmin")
    assert da.dims == ("time", "y", "x")
    assert da["time"].values[0] == np.datetime64("2025-05-01")
    assert da.attrs["prism_element"] == "tmin"
    assert da.attrs["units"] == "degC"
    # Per-date provenance is a time coordinate even for a single date, so the
    # read is the same shape a multi-date cube needs.
    only = da.sel(time=np.datetime64("2025-05-01"))
    assert only.coords["prism_release_date"].item() == "2025-05-03"
    assert only.coords["prism_grid_count"].item() == 8
    assert only.coords["prism_provisional_cutoff"].item() == "2026-01-31"
    # cropped to the fetch area, not full fixture extent.
    assert da.sizes["x"] <= 5 and da.sizes["y"] <= 5


def test_repeat_fetch_is_served_from_disk(tmp_path) -> None:
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates=["2025-05-01"], geometry=AREA, _fetcher=fake
    )
    with pytest.warns(pc.AlreadyPresentWarning):
        dest.fetch(element="tmin", dates=["2025-05-01"])  # same date again — all present
    assert fake.grid_calls == ["tmin:20250501"]  # fetched once; the re-run skipped it (F2)


def test_extend_and_stack(tmp_path) -> None:
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=["2025-05-01", "2025-05-02"],
        geometry=AREA,
        _fetcher=fake,
    )
    da = dest.to_dataarray("tmin")
    assert list(da["time"].values) == [np.datetime64("2025-05-01"), np.datetime64("2025-05-02")]
    assert "prism_release_date" in da.coords  # per-date provenance rides the time axis


def test_to_dataset_two_elements(tmp_path) -> None:
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates=["2025-05-01"], geometry=AREA, _fetcher=fake
    )
    dest.fetch(element="tmax", dates=["2025-05-01"])
    ds = dest.to_dataset(["tmin", "tmax"])
    assert set(ds.data_vars) == {"tmin", "tmax"}
    assert ds.attrs["prism_region"] == "us"


def test_fetch_element_list_downloads_each(tmp_path) -> None:
    # a multi-variable fetch is several downloads in one call, one file per variable.
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element=["tmin", "tmax"], dates="2025-05-01", geometry=AREA, _fetcher=fake
    )
    assert set(fake.grid_calls) == {"tmin:20250501", "tmax:20250501"}
    ds = dest.to_dataset(["tmin", "tmax"])
    assert set(ds.data_vars) == {"tmin", "tmax"}


def test_destination_fetch_element_list_extends(tmp_path) -> None:
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates="2025-05-01", geometry=AREA, _fetcher=fake
    )
    dest.fetch(element=["tmax", "tmean"], dates="2025-05-01")
    assert set(fake.grid_calls) == {"tmin:20250501", "tmax:20250501", "tmean:20250501"}


def test_fetch_partial_failure_keeps_earlier_variables(tmp_path) -> None:
    # if one variable has no grid, the ones already fetched stay on disk and the call raises naming
    # the gap — never a silently partial destination (design §7). Still catchable as the broader
    # GridUnavailable, which is what `IncompleteFetch` subclasses.
    class FailOnTmax(FakeFetcher):
        def grid(self, *, ftp_url: str, mirror_url: str):
            if "_tmax_" in ftp_url:
                raise pc.GridUnavailable("no tmax grid for this date")
            return super().grid(ftp_url=ftp_url, mirror_url=mirror_url)

    with pytest.raises(pc.GridUnavailable):
        pc.fetch(
            tmp_path / "nm",
            element=["tmin", "tmax"],
            dates="2025-05-01",
            geometry=AREA,
            _fetcher=FailOnTmax(),
        )
    # tmin (fetched before tmax failed) is on disk; reopening finds it, and tmax is absent.
    reopened = pc.open(tmp_path / "nm")
    assert reopened.to_dataarray("tmin").attrs["prism_element"] == "tmin"
    # a variable this destination does not hold is a different failure from a fetch problem
    with pytest.raises(pc.ElementNotStored):
        reopened.to_dataarray("tmax")


def test_replace_with_changed_vintage_warns(tmp_path) -> None:
    # replacing a stored grid with a newer PRISM release date warns (old -> new) and overwrites.
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates="2025-05-01", geometry=AREA, _fetcher=FakeFetcher()
    )  # stored release_date 2025-05-03

    class Newer(FakeFetcher):
        def metadata(self, url: str) -> str:
            parts = _url_parts(url)
            element = parts[2]
            if len(parts) >= 5 and parts[3] != parts[4]:
                return f"2026-01-31 2026-07-31 {element} 8 https://x\n"
            d = parts[3]
            return f"{d[:4]}-{d[4:6]}-{d[6:8]} 2025-05-20 {element} 8 https://x"  # advanced date

    dest._fetcher = Newer()
    with pytest.warns(pc.ReplaceWarning, match="2025-05-03 -> 2025-05-20"):
        dest.fetch(element="tmin", dates="2025-05-01", replace=True)
    # the manifest now records the new vintage.
    info = dest.release_info(element="tmin")
    assert info[0].release_date == "2025-05-20"


def test_replace_same_vintage_does_not_warn(tmp_path, recwarn) -> None:
    # re-fetching the identical vintage (same release date) is a no-op swap — no ReplaceWarning.
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates="2025-05-01", geometry=AREA, _fetcher=FakeFetcher()
    )
    dest._fetcher = FakeFetcher()  # still reports 2025-05-03
    dest.fetch(element="tmin", dates="2025-05-01", replace=True)
    assert not [w for w in recwarn.list if issubclass(w.category, pc.ReplaceWarning)]


def test_all_present_warns_nothing_fetched(tmp_path) -> None:
    # replace=False when every requested date is already stored: warn that nothing was fetched.
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates="2025-05-01", geometry=AREA, _fetcher=fake
    )
    fake.grid_calls.clear()
    with pytest.warns(pc.AlreadyPresentWarning, match="already present"):
        dest.fetch(element="tmin", dates="2025-05-01")  # replace defaults to False
    assert fake.grid_calls == []  # nothing downloaded


def test_partial_present_does_not_warn_all_present(tmp_path, recwarn) -> None:
    # one date stored, one new: a normal resume, not an all-present case.
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates="2025-05-01", geometry=AREA, _fetcher=fake
    )
    dest.fetch(element="tmin", dates=["2025-05-01", "2025-05-02"])  # 05-01 present, 05-02 new
    assert not [w for w in recwarn.list if issubclass(w.category, pc.AlreadyPresentWarning)]


def test_remove_accepts_dashed_dates(tmp_path) -> None:
    # remove must normalize the date form to the stored token, or it silently removes nothing.
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates="2025-05-01", geometry=AREA, _fetcher=fake
    )
    removed = dest.remove(dates=["2025-05-01"], elements=["tmin"])  # dashed, as a user would type
    assert removed == [("tmin", "us", "800m", "20250501")]
    # the destination is now empty of tmin, which is a different thing from a fetch failure
    with pytest.raises(pc.ElementNotStored):
        dest.to_dataarray("tmin")  # gone


def test_extract_single_point_is_time_only(tmp_path) -> None:
    # the data contract (§3): one point → (time,), not (time, point=1).
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates=["2025-05-01"], geometry=AREA, _fetcher=fake
    )
    series = dest.extract_points([(-108.93, 36.93)], element="tmin", ids=["A"])
    assert series.dims == ("time",)
    assert str(series["point"].values) == "A"


def test_extract_several_points_is_time_point(tmp_path) -> None:
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates=["2025-05-01"], geometry=AREA, _fetcher=fake
    )
    series = dest.extract_points([(-108.93, 36.93), (-108.90, 36.90)], element="tmin")
    assert series.dims == ("time", "point")
    assert series.sizes["point"] == 2


def test_open_reads_manifest_without_network(tmp_path) -> None:
    fake = FakeFetcher()
    pc.fetch(tmp_path / "nm", element="tmin", dates=["2025-05-01"], geometry=AREA, _fetcher=fake)
    reopened = pc.open(tmp_path / "nm")  # no fetcher passed — must not need the network
    assert reopened.geometry.equals(AREA)
    da = reopened.to_dataarray("tmin")
    assert da.attrs["prism_element"] == "tmin"


def test_release_info_reads_the_manifest_offline(tmp_path) -> None:
    # release_info reports the stored (as-fetched) metadata and must not touch the network.
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates=["2025-05-01"], geometry=AREA, _fetcher=fake
    )

    class NoNetwork(FakeFetcher):
        def metadata(self, url: str) -> str:
            raise AssertionError("release_info must not touch the network")

        def grid(self, **k):
            raise AssertionError("release_info must not fetch a grid")

    dest._fetcher = NoNetwork()
    info = dest.release_info(element="tmin")
    assert len(info) == 1
    assert info[0].element == "tmin"
    assert info[0].data_date == "20250501"
    assert info[0].release_date == "2025-05-03"  # as recorded at fetch
    assert info[0].grid_count == 8
    assert info[0].provisional is False


def test_release_info_whole_directory_covers_every_element(tmp_path) -> None:
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element=["tmin", "tmax"], dates="2025-05-01", geometry=AREA, _fetcher=fake
    )
    assert {r.element for r in dest.release_info()} == {"tmin", "tmax"}


def test_release_info_provisional_filter(tmp_path) -> None:
    # provisional is a field on each record (replacing provisional_grids): filter for it.
    class ProvisionalMeta(FakeFetcher):
        def metadata(self, url: str) -> str:
            parts = _url_parts(url)
            element = parts[2]
            if len(parts) >= 5:  # the fetch-time boundary walk needs a stable row
                return f"2025-04-01 2025-05-01 {element} 8 https://x\n"
            d = parts[3]  # count 3 (below the daily max of 8) → provisional
            return f"{d[:4]}-{d[4:6]}-{d[6:8]} 2025-05-03 {element} 3 https://x"

    dest = pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=["2025-05-01"],
        geometry=AREA,
        _fetcher=ProvisionalMeta(),
    )
    provisional = [r.data_date for r in dest.release_info() if r.provisional]
    assert provisional == ["20250501"]


def test_release_info_missing_metadata_is_none_not_provisional(tmp_path) -> None:
    # a grid stored while the metadata service was down has unknown version status: None not False.
    from prism_climate._errors import TransientError

    class NoMeta(FakeFetcher):
        def metadata(self, url: str) -> str:
            raise TransientError("service down")

    with pytest.warns(pc.ProvenanceWarning):
        dest = pc.fetch(
            tmp_path / "nm", element="tmin", dates="2025-05-01", geometry=AREA, _fetcher=NoMeta()
        )
    info = dest.release_info()
    assert info[0].grid_count is None
    assert info[0].provisional is None


def test_check_updates_detects_advanced_release(tmp_path) -> None:
    # check_updates pings and returns stored grids PRISM has re-released; no grid download.
    dest = pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=["2025-05-01", "2025-05-02"],
        geometry=AREA,
        _fetcher=FakeFetcher(),  # stored release_date 2025-05-03
    )

    class Advanced(FakeFetcher):
        def metadata(self, url: str) -> str:
            element = _url_parts(url)[2]
            return (
                f"2025-05-01 2025-05-20 {element} 8 https://x\n"  # newer than stored
                f"2025-05-02 2025-05-20 {element} 8 https://x\n"
            )

        def grid(self, **k):
            raise AssertionError("check_updates must not fetch a grid")

    dest._fetcher = Advanced()
    assert set(dest.check_updates(element="tmin")) == {
        ("tmin", "us", "800m", "20250501"),
        ("tmin", "us", "800m", "20250502"),
    }


def test_check_updates_empty_when_unchanged(tmp_path) -> None:
    # stored release date still matches the live one → nothing stale.
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates="2025-05-01", geometry=AREA, _fetcher=FakeFetcher()
    )
    dest._fetcher = FakeFetcher()  # its range branch echoes the stored 2025-05-03
    assert dest.check_updates(element="tmin") == []


def test_provisional_boundary(tmp_path) -> None:
    fake = FakeFetcher()
    boundary = pc.provisional_boundary("tmin", res="800m", _fetcher=fake)
    assert boundary == "2026-01-31"


def test_mirror_fallback_when_ftp_cannot_connect() -> None:
    # _LiveFetcher falls back to the HTTPS mirror when the FTP connection cannot be opened.
    zipped = build_grid_zip(element="tmin", date="20250501")

    class FailingFTP:
        def __init__(self, *a, **k) -> None:
            raise OSError("egress firewall blocks passive FTP")

    class FakeResponse:
        status_code = 200
        content = zipped.content

    class FakeSession:
        def get(self, url, **kwargs):
            return FakeResponse()

    def factory():
        raise OSError("cannot connect")

    fetcher = pc._LiveFetcher(ftp_factory=factory, session=FakeSession(), min_interval=0.0)
    result = fetcher.grid(
        ftp_url="ftp://prism.oregonstate.edu/x/" + zipped.filename,
        mirror_url="https://data.prism.oregonstate.edu/x/" + zipped.filename,
    )
    assert result.source == "mirror"
    assert result.content == zipped.content


def test_an_absence_on_ftp_is_confirmed_against_the_mirror() -> None:
    """**Reverses an earlier decision.** This used to assert that a 550 was
    terminal and "must not be silently retried on the mirror" — on the reasoning
    that a missing grid is a fact and falling through would mask it.

    That rested on 550 meaning "PRISM has no such grid". It does not: PRISM's
    record has no gaps (findings §7), and FTP and the mirror are two copies of
    one tree that can disagree while either is mid-update. So an absence is not
    believed until both have been asked, and the error still raised is the
    mirror's.

    Nothing is masked — the failure still surfaces as `GridUnavailable`; it just
    takes both copies to establish it.
    """

    class FakeFTP:
        def login(self, **k) -> None: ...
        def set_pasv(self, v) -> None: ...
        def retrbinary(self, cmd, cb) -> None:
            raise ftplib.error_perm("550 No such file")

        def quit(self) -> None: ...

    class MirrorAlsoLacksIt:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, url: str, **kwargs: object):
            self.calls += 1
            return _Missing()

    class _Missing:
        status_code = 404
        content = b""
        text = ""
        headers: dict[str, str] = {}

    session = MirrorAlsoLacksIt()
    fetcher = pc._LiveFetcher(
        ftp_factory=lambda: FakeFTP(),
        session=session,
        min_interval=0.0,
        sleep=lambda _s: None,
    )
    with pytest.raises(pc.GridUnavailable):
        fetcher.grid(
            ftp_url="ftp://prism.oregonstate.edu/x/missing.zip",
            mirror_url="https://data.prism.oregonstate.edu/x/missing.zip",
        )

    assert session.calls, "the mirror was never asked; an absence needs both copies"


# --- Fix 1: contiguous start/end range (additive to dates=) ---------------------------------


def test_fetch_start_end_range(tmp_path) -> None:
    fake = FakeFetcher()
    pc.fetch(
        tmp_path / "nm",
        element="tmin",
        start="2024-05-01",
        end="2024-05-03",
        geometry=AREA,
        _fetcher=fake,
    )
    assert fake.grid_calls == ["tmin:20240501", "tmin:20240502", "tmin:20240503"]


def test_fetch_scattered_list_still_works(tmp_path) -> None:
    # the list form (contiguous or not) is untouched by adding start/end.
    fake = FakeFetcher()
    pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=["2024-05-01", "2024-05-15"],
        geometry=AREA,
        _fetcher=fake,
    )
    assert fake.grid_calls == ["tmin:20240501", "tmin:20240515"]


def test_fetch_single_date_still_works(tmp_path) -> None:
    fake = FakeFetcher()
    pc.fetch(tmp_path / "nm", element="tmin", dates="2024-05-01", geometry=AREA, _fetcher=fake)
    assert fake.grid_calls == ["tmin:20240501"]


def test_fetch_both_dates_and_range_raises(tmp_path) -> None:
    with pytest.raises(ValueError):
        pc.fetch(
            tmp_path / "nm",
            element="tmin",
            dates=["2024-05-01"],
            start="2024-05-01",
            end="2024-05-03",
            geometry=AREA,
            _fetcher=FakeFetcher(),
        )


def test_fetch_neither_dates_nor_range_raises(tmp_path) -> None:
    with pytest.raises(ValueError):
        pc.fetch(tmp_path / "nm", element="tmin", geometry=AREA, _fetcher=FakeFetcher())


def test_destination_fetch_range_resumes(tmp_path) -> None:
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates=["2024-05-01"], geometry=AREA, _fetcher=fake
    )
    dest.fetch(element="tmin", start="2024-05-01", end="2024-05-03")  # 05-01 already stored
    assert fake.grid_calls == ["tmin:20240501", "tmin:20240502", "tmin:20240503"]


# --- Fix 2: normals get their own destination -----------------------------------------------


def test_fetch_normals_creates_normals_destination(tmp_path) -> None:
    fake = FakeFetcher()
    norm = pc.fetch_normals(
        tmp_path / "norm",
        element="tmin",
        timestep="monthly",
        period="202005",
        geometry=AREA,
        _fetcher=fake,
    )
    da = norm.to_dataarray("tmin")
    assert da.attrs["prism_normals_period"] == "1991-2020"
    assert da.attrs["prism_normals_version"] == "M5"
    assert "prism_release_date" not in da.attrs  # the version machinery does not apply
    assert "prism_grid_count" not in da.attrs


def test_fetch_normals_period_list_stacks(tmp_path) -> None:
    fake = FakeFetcher()
    norm = pc.fetch_normals(
        tmp_path / "norm",
        element="tmin",
        timestep="monthly",
        period=["202005", "202006"],
        geometry=AREA,
        _fetcher=fake,
    )
    da = norm.to_dataarray("tmin")
    assert da.sizes["time"] == 2


def test_normals_destination_refuses_timeseries_fetch(tmp_path) -> None:
    norm = pc.fetch_normals(
        tmp_path / "norm",
        element="tmin",
        timestep="monthly",
        period="202005",
        geometry=AREA,
        _fetcher=FakeFetcher(),
    )
    with pytest.raises(pc.PermanentError):
        norm.fetch(element="tmin", dates=["2024-05-01"])


def test_timeseries_destination_refuses_normals_fetch(tmp_path) -> None:
    ts = pc.fetch(
        tmp_path / "nm", element="tmin", dates=["2024-05-01"], geometry=AREA, _fetcher=FakeFetcher()
    )
    with pytest.raises(pc.PermanentError):
        ts.fetch_normals(element="tmin", timestep="monthly", period="202005")


def test_fetch_into_wrong_kind_destination_raises(tmp_path) -> None:
    pc.fetch_normals(
        tmp_path / "d",
        element="tmin",
        timestep="monthly",
        period="202005",
        geometry=AREA,
        _fetcher=FakeFetcher(),
    )
    with pytest.raises(pc.PermanentError):
        pc.fetch(
            tmp_path / "d",
            element="tmin",
            dates=["2024-05-01"],
            geometry=AREA,
            _fetcher=FakeFetcher(),
        )


def test_open_preserves_kind(tmp_path) -> None:
    pc.fetch_normals(
        tmp_path / "norm",
        element="tmin",
        timestep="monthly",
        period="202005",
        geometry=AREA,
        _fetcher=FakeFetcher(),
    )
    reopened = pc.open(tmp_path / "norm")
    with pytest.raises(pc.PermanentError):
        reopened.fetch(element="tmin", dates=["2024-05-01"])


# --- review fixes: monthly provisional, boundary cap, staleness -----------------------------


def _url_parts(url: str) -> list[str]:
    return url.split("/prism/data/get/releaseDate/")[1].split("?")[0].split("/")


def test_release_info_monthly_uses_max_7(tmp_path) -> None:
    # a stored monthly grid at count 7 is stable (monthly maxes at 7, not 8), so NOT provisional.
    class MonthlyMeta(FakeFetcher):
        def metadata(self, url: str) -> str:
            parts = _url_parts(url)
            element = parts[2]
            if len(parts) >= 5:
                return f"2024-01 2024-07-31 {element} 7 https://x\n"
            d = parts[3]  # a monthly token YYYYMM
            return f"{d[:4]}-{d[4:6]} 2024-07-31 {element} 7 https://x"  # stored count 7

    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates=["2024-01"], geometry=AREA, _fetcher=MonthlyMeta()
    )
    info = dest.release_info(element="tmin")
    assert info[0].grid_count == 7 and info[0].provisional is False  # monthly max reached


def test_provisional_boundary_caps_range_end() -> None:
    # PRISM refuses a range past its newest date; the walk must read the valid end and retry.
    class Refusing:
        def metadata(self, url: str) -> str:
            parts = _url_parts(url)
            if parts[4].endswith("31"):  # pretend the 31st is past the newest published grid
                return "Invalid date: 20260831 / Valid day ranges for the given month are 1 to 26"
            element = parts[2]
            return (
                f"2026-01-15 2026-07-31 {element} 8 https://x\n"
                f"2026-01-31 2026-07-31 {element} 8 https://x\n"
            )

        def grid(self, **k):  # never called here
            raise AssertionError("provisional_boundary must not fetch a grid")

    boundary = pc.provisional_boundary("tmin", res="800m", _fetcher=Refusing(), today="2026-08-31")
    assert boundary == "2026-01-31"


def test_metadata_outage_warns_but_stores_the_grid(tmp_path) -> None:
    # the file download works but the metadata service is down: the grid is still stored, a loud
    # warning fires, and the version fields are simply absent — the fetch does not abort.
    from prism_climate._errors import TransientError

    class NoMeta(FakeFetcher):
        def metadata(self, url: str) -> str:
            raise TransientError("releaseDate service unavailable")

    with pytest.warns(pc.ProvenanceWarning):
        dest = pc.fetch(
            tmp_path / "nm", element="tmin", dates=["2025-05-01"], geometry=AREA, _fetcher=NoMeta()
        )
    da = dest.to_dataarray("tmin")
    assert da.attrs["prism_element"] == "tmin"  # the grid is stored and valid
    assert "prism_provisional_cutoff" not in da.attrs  # the missing fields are absent, not None
    assert "prism_release_date" not in da.attrs
    assert "prism_grid_count" not in da.attrs
