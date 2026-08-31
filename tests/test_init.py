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

from .fixtures import build_grid_zip, build_normals_zip

# A small area inside the default fixture grid extent (west -109, north 37).
AREA = box(-108.99, 36.85, -108.87, 36.98)


class FakeFetcher:
    """Serves fixture grid packages and canned releaseDate metadata. Counts file fetches."""

    def __init__(self) -> None:
        self.grid_calls: list[str] = []

    def grid(self, *, ftp_url: str, mirror_url: str) -> Fetched:
        base = ftp_url.rsplit("/", 1)[-1]
        if base.endswith("_avg_30y.zip"):  # prism_<el>_<region>_<restoken>_<period>_avg_30y.zip
            _, element, region, res_token, period = base.removesuffix("_avg_30y.zip").split("_", 4)
            self.grid_calls.append(f"{element}:normal:{period}")
            zip_bytes, filename = build_normals_zip(
                element=element,
                region=region,
                res_token=res_token,
                period_token=period,
                timestep="monthly",
            )
            return Fetched(content=zip_bytes, filename=filename, source="ftp")
        _, element, region, res_token, date_zip = base.split("_", 4)
        date = date_zip.removesuffix(".zip")
        self.grid_calls.append(f"{element}:{date}")
        zip_bytes, filename = build_grid_zip(
            element=element, region=region, res_token=res_token, date=date
        )
        return Fetched(content=zip_bytes, filename=filename, source="ftp")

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
    assert da.attrs["prism_release_date"] == "2025-05-03"
    assert da.attrs["prism_grid_count"] == 8
    assert da.attrs["prism_provisional_cutoff"] == "2026-01-31"  # newest count-8 date in the walk
    # cropped to the fetch area, not full fixture extent.
    assert da.sizes["x"] <= 5 and da.sizes["y"] <= 5


def test_repeat_fetch_is_served_from_disk(tmp_path) -> None:
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates=["2025-05-01"], geometry=AREA, _fetcher=fake
    )
    dest.fetch(element="tmin", dates=["2025-05-01"])  # same date again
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
    # if one variable's download fails, the ones already fetched stay on disk and the call raises
    # naming the failure — never a silently partial destination (design §7).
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
    with pytest.raises(pc.GridUnavailable):
        reopened.to_dataarray("tmax")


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


def test_release_info_explicit_range(tmp_path) -> None:
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates=["2025-05-01"], geometry=AREA, _fetcher=fake
    )
    info = dest.release_info(element="tmin", start="2025-05-01", end="2025-05-01")
    assert info[0].element == "tmin"
    assert info[0].grid_count == 8
    assert info[0].provisional is False


def test_release_info_whole_directory_covers_every_element(tmp_path) -> None:
    # no args -> every stored element, range inferred from the manifest.
    fake = FakeFetcher()
    dest = pc.fetch(
        tmp_path / "nm", element=["tmin", "tmax"], dates="2025-05-01", geometry=AREA, _fetcher=fake
    )
    info = dest.release_info()
    assert {r.element for r in info} == {"tmin", "tmax"}
    assert all(r.stale is False for r in info)  # stored release date matches the live one


def test_release_info_reports_only_stored_grids_not_the_whole_span(tmp_path) -> None:
    # two dates far apart: the walk may span everything between, but release_info reports only the
    # two grids actually held, not every date in the range.
    class WideRange(FakeFetcher):
        def metadata(self, url: str) -> str:
            # the service returns a row for every day in the requested span (May 1-20 here), far
            # more than the two dates actually stored.
            element = _url_parts(url)[2]
            rows = [f"2025-05-{day:02d} 2025-05-03 {element} 8 https://x" for day in range(1, 21)]
            return "\n".join(rows)

    dest = pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=["2025-05-01", "2025-05-20"],
        geometry=AREA,
        _fetcher=FakeFetcher(),
    )
    dest._fetcher = WideRange()
    info = dest.release_info(element="tmin")
    assert {r.data_date for r in info} == {"2025-05-01", "2025-05-20"}  # only the two stored


def test_release_info_stale_flag(tmp_path) -> None:
    # a stored grid whose live release date has advanced is flagged stale; the filter finds it.
    dest = pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=["2025-05-01", "2025-05-02"],
        geometry=AREA,
        _fetcher=FakeFetcher(),  # stored release_date 2025-05-03
    )

    class Advanced(FakeFetcher):
        def metadata(self, url: str) -> str:
            element = url.split("/releaseDate/")[1].split("?")[0].split("/")[2]
            return (
                f"2025-05-01 2025-05-20 {element} 8 https://x\n"  # newer than stored
                f"2025-05-02 2025-05-20 {element} 8 https://x\n"
            )

        def grid(self, **k):
            raise AssertionError("release_info must not fetch a grid")

    dest._fetcher = Advanced()
    info = dest.release_info(element="tmin")
    assert all(r.stale is True for r in info)
    stale = [r.data_date for r in info if r.stale]  # the documented one-liner replacing stale_grids
    assert set(stale) == {"2025-05-01", "2025-05-02"}


def test_release_info_unfetched_date_has_stale_none(tmp_path) -> None:
    # an explicit range may include dates not in the store; those have nothing to compare.
    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates="2025-05-01", geometry=AREA, _fetcher=FakeFetcher()
    )

    class Range(FakeFetcher):
        def metadata(self, url: str) -> str:
            element = url.split("/releaseDate/")[1].split("?")[0].split("/")[2]
            return (
                f"2025-05-01 2025-05-03 {element} 8 https://x\n"  # stored
                f"2025-05-09 2025-05-11 {element} 8 https://x\n"  # NOT stored
            )

    dest._fetcher = Range()
    info = {
        r.data_date: r
        for r in dest.release_info(element="tmin", start="2025-05-01", end="2025-05-09")
    }
    assert info["2025-05-01"].stale is False  # stored, matches
    assert info["2025-05-09"].stale is None  # not stored, nothing to compare


def test_provisional_boundary(tmp_path) -> None:
    fake = FakeFetcher()
    boundary = pc.provisional_boundary("tmin", res="800m", _fetcher=fake)
    assert boundary == "2026-01-31"


def test_mirror_fallback_when_ftp_cannot_connect() -> None:
    # _LiveFetcher falls back to the HTTPS mirror when the FTP connection cannot be opened.
    zip_bytes, filename = build_grid_zip(element="tmin", date="20250501")

    class FailingFTP:
        def __init__(self, *a, **k) -> None:
            raise OSError("egress firewall blocks passive FTP")

    class FakeResponse:
        status_code = 200
        content = zip_bytes

    class FakeSession:
        def get(self, url, **kwargs):
            return FakeResponse()

    def factory():
        raise OSError("cannot connect")

    fetcher = pc._LiveFetcher(ftp_factory=factory, session=FakeSession(), min_interval=0.0)
    result = fetcher.grid(
        ftp_url="ftp://prism.oregonstate.edu/x/" + filename,
        mirror_url="https://data.prism.oregonstate.edu/x/" + filename,
    )
    assert result.source == "mirror"
    assert result.content == zip_bytes


def test_ftp_error_perm_is_not_masked_as_mirror() -> None:
    # a 550 (missing grid) is terminal — it must not be silently retried on the mirror.
    class FakeFTP:
        def login(self, **k) -> None: ...
        def set_pasv(self, v) -> None: ...
        def retrbinary(self, cmd, cb) -> None:
            raise ftplib.error_perm("550 No such file")

        def quit(self) -> None: ...

    fetcher = pc._LiveFetcher(ftp_factory=lambda: FakeFTP(), min_interval=0.0)
    with pytest.raises(pc.GridUnavailable):
        fetcher.grid(
            ftp_url="ftp://prism.oregonstate.edu/x/missing.zip",
            mirror_url="https://data.prism.oregonstate.edu/x/missing.zip",
        )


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
    # a stable monthly grid tops out at 7, not 8 — a count-7 monthly grid is NOT provisional.
    class MonthlyMeta(FakeFetcher):
        def metadata(self, url: str) -> str:
            element = _url_parts(url)[2]
            return (
                f"2024-01 2024-07-31 {element} 7 https://x\n"
                f"2024-02 2024-07-31 {element} 6 https://x\n"
            )

    dest = pc.fetch(
        tmp_path / "nm", element="tmin", dates=["2025-05-01"], geometry=AREA, _fetcher=FakeFetcher()
    )
    dest._fetcher = MonthlyMeta()
    info = dest.release_info(element="tmin", start="2024-01", end="2024-02")
    assert info[0].grid_count == 7 and info[0].provisional is False  # monthly max reached
    assert info[1].grid_count == 6 and info[1].provisional is True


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


def test_provisional_grids_from_manifest(tmp_path) -> None:
    # a stored grid whose grid count is below the daily max is reported provisional — no network.
    class ProvisionalMeta(FakeFetcher):
        def metadata(self, url: str) -> str:
            parts = _url_parts(url)
            element = parts[2]
            if len(parts) >= 5:  # the boundary walk during the fetch needs a stable row
                return f"2025-04-01 2025-05-01 {element} 8 https://x\n"
            date = parts[3]
            d = f"{date[:4]}-{date[4:6]}-{date[6:8]}"
            return f"{d} 2025-05-03 {element} 3 https://x"  # stored grid count 3 → provisional

    dest = pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates=["2025-05-01"],
        geometry=AREA,
        _fetcher=ProvisionalMeta(),
    )
    assert dest.provisional_grids(element="tmin") == [("tmin", "us", "800m", "20250501")]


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
