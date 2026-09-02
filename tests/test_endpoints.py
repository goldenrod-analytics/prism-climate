"""Pure string construction for PRISM's file paths and metadata URLs (design.md §2 `_endpoints`).

No network. Every assertion is a string comparison. These pin PRISM's path shapes — the corrected
live tree order (dataset before resolution), the resolution-token quirk (`4km`/`800m` in the path,
`25m`/`30s` in the filename), the normals tree, and the two metadata services — plus the cases that
must raise rather than build a doomed path.
"""

from __future__ import annotations

import pytest

from prism_climate import _endpoints as ep
from prism_climate._errors import (
    DateOutOfRange,
    UnknownDataset,
    UnknownElement,
    UnknownRegion,
    UnknownResolution,
)

# --- FTP grid paths: the live tree order, corrected against the PDF -------------------------


def test_ftp_grid_path_daily_uses_live_order() -> None:
    # dataset (`an`) comes BEFORE resolution (`800m`) — the live server, not the PDF (findings §5).
    path = ep.ftp_grid_path("tmin", "2025-05-01", res="800m", region="us")
    assert path == (
        "ftp://prism.oregonstate.edu/time_series/us/an/800m/tmin/daily/2025/"
        "prism_tmin_us_30s_20250501.zip"
    )


def test_ftp_grid_path_dataset_segment_precedes_resolution() -> None:
    path = ep.ftp_grid_path("tmax", "20250101", res="4km")
    body = path.split("/time_series/")[1]
    segments = body.split("/")
    # region / dataset / resolution / element / timestep / year / filename
    assert segments[0] == "us"
    assert segments[1] == "an"
    assert segments[2] == "4km"
    assert segments.index("an") < segments.index("4km")


def test_res_token_swap_in_filename() -> None:
    # request path token 4km/800m appears as 25m/30s in the filename (findings §0).
    assert ep.ftp_grid_path("ppt", "20250101", res="4km").endswith("prism_ppt_us_25m_20250101.zip")
    assert ep.ftp_grid_path("ppt", "20250101", res="800m").endswith("prism_ppt_us_30s_20250101.zip")


def test_ftp_grid_path_monthly_and_annual_live_under_monthly() -> None:
    monthly = ep.ftp_grid_path("tmean", "2025-05", res="800m")
    assert "/monthly/2025/prism_tmean_us_30s_202505.zip" in monthly
    # the annual grid is the bare-year file inside monthly/, not an annual/ directory.
    annual = ep.ftp_grid_path("tmean", "2025", res="800m")
    assert "/monthly/2025/prism_tmean_us_30s_2025.zip" in annual


def test_the_dataset_segment_is_an_and_only_an() -> None:
    """This asserted the opposite until 2026-09-02 — that `lt` was expressible —
    which contradicted requirements §2 ("we want `an` ... never `lt`") from the
    first commit, with this test defending the contradiction."""
    assert "/us/an/" in ep.ftp_grid_path("ppt", "20250101")

    with pytest.raises(UnknownDataset):
        ep.ftp_grid_path("ppt", "20250101", dataset="lt")


# --- HTTPS mirror: the same tree path under a different prefix -------------------------------


def test_mirror_grid_url_is_same_tree_path() -> None:
    ftp = ep.ftp_grid_path("tmin", "20250501", res="800m")
    mirror = ep.mirror_grid_url("tmin", "20250501", res="800m")
    assert mirror.startswith("https://data.prism.oregonstate.edu/")
    # identical body: FTP and mirror resolve to the same file.
    assert (
        ftp.split("prism.oregonstate.edu", 1)[1] == mirror.split("data.prism.oregonstate.edu", 1)[1]
    )


# --- Normals: the /normals/ tree, 2020 placeholder period -----------------------------------


def test_ftp_normals_path_monthly() -> None:
    path = ep.ftp_normals_path("tmin", "202005", "monthly", res="800m")
    assert path == (
        "ftp://prism.oregonstate.edu/normals/us/800m/tmin/monthly/"
        "prism_tmin_us_30s_202005_avg_30y.zip"
    )


def test_ftp_normals_path_daily_and_annual() -> None:
    daily = ep.ftp_normals_path("ppt", "20200501", "daily", res="800m")
    assert daily.endswith("/normals/us/800m/ppt/daily/prism_ppt_us_30s_20200501_avg_30y.zip")
    # annual normal is the bare-year file in the monthly directory (no annual/ folder).
    annual = ep.ftp_normals_path("ppt", "2020", "monthly", res="800m")
    assert annual.endswith("/normals/us/800m/ppt/monthly/prism_ppt_us_30s_2020_avg_30y.zip")


def test_mirror_normals_url_matches_ftp_body() -> None:
    ftp = ep.ftp_normals_path("tmax", "202005", "monthly", res="4km")
    mirror = ep.mirror_normals_url("tmax", "202005", "monthly", res="4km")
    assert mirror.startswith("https://data.prism.oregonstate.edu/")
    assert (
        ftp.split("prism.oregonstate.edu", 1)[1] == mirror.split("data.prism.oregonstate.edu", 1)[1]
    )


def test_solar_normals_only_at_800m_monthly() -> None:
    # solar is a normals-only, 800m-only, monthly-only product (requirements §2, findings §3).
    assert ep.ftp_normals_path("soltotal", "202005", "monthly", res="800m").endswith(
        "prism_soltotal_us_30s_202005_avg_30y.zip"
    )
    with pytest.raises(UnknownResolution):
        ep.ftp_normals_path("soltotal", "202005", "monthly", res="4km")


def test_solar_not_available_as_time_series_in_this_release() -> None:
    # solar time-series is deferred (requirements §9); the grid path rejects it.
    with pytest.raises(UnknownElement):
        ep.ftp_grid_path("soltotal", "20250101", res="800m")


# --- Metadata URLs: the web service (services.nacse.org) -------------------------------------


def test_releasedate_url_single_date() -> None:
    url = ep.releasedate_url("tmax", "2025-05-01", res="800m", region="us")
    assert url == "https://services.nacse.org/prism/data/get/releaseDate/us/800m/tmax/20250501"


def test_releasedate_url_range_and_json() -> None:
    url = ep.releasedate_url("tmax", "20250401", res="800m", date2="20250501", as_json=True)
    assert url == (
        "https://services.nacse.org/prism/data/get/releaseDate/us/800m/tmax/"
        "20250401/20250501?json=true"
    )


def test_gridcount_url_has_no_resolution_segment() -> None:
    # gridCount omits <res> — the update number is identical across resolutions (requirements §2).
    url = ep.gridcount_url("tmin", "2025-05-01", region="us")
    assert url == "https://services.nacse.org/prism/data/get/gridCount/us/tmin/20250501"
    assert "/800m/" not in url and "/4km/" not in url


# --- Validation: raise rather than build a doomed path --------------------------------------


def test_unknown_element_raises() -> None:
    with pytest.raises(UnknownElement):
        ep.ftp_grid_path("humidity", "20250101")


def test_unimplemented_region_raises() -> None:
    # hi/ak/pr are real PRISM regions but not implemented here; only `us` is (requirements §8).
    with pytest.raises(UnknownRegion):
        ep.ftp_grid_path("tmin", "20250101", region="ak")
    with pytest.raises(UnknownRegion):
        ep.ftp_grid_path("tmin", "20250101", region="mars")


def test_400m_raises_with_its_specific_reason() -> None:
    with pytest.raises(UnknownResolution, match="not yet served"):
        ep.ftp_grid_path("tmin", "20250101", res="400m")


def test_unknown_resolution_raises() -> None:
    with pytest.raises(UnknownResolution):
        ep.ftp_grid_path("tmin", "20250101", res="1km")


def test_daily_date_before_1981_out_of_range() -> None:
    with pytest.raises(DateOutOfRange):
        ep.ftp_grid_path("tmin", "1980-12-31", res="800m")


def test_monthly_and_annual_before_1895_out_of_range() -> None:
    with pytest.raises(DateOutOfRange):
        ep.ftp_grid_path("ppt", "189412", res="800m")
    with pytest.raises(DateOutOfRange):
        ep.ftp_grid_path("ppt", "1894", res="800m")


def test_malformed_date_raises() -> None:
    with pytest.raises(ValueError):
        ep.ftp_grid_path("tmin", "not-a-date")
    with pytest.raises(ValueError):
        ep.ftp_grid_path("tmin", "2025-13-01")  # month 13 is not a calendar date


# --- expand_range: contiguous date ranges ---------------------------------------------------


def test_expand_range_daily_inclusive() -> None:
    assert ep.expand_range("2024-05-01", "2024-05-03") == ["20240501", "20240502", "20240503"]


def test_expand_range_daily_across_month_boundary() -> None:
    # April has 30 days; the range must cross into May correctly.
    assert ep.expand_range("2024-04-29", "2024-05-02") == [
        "20240429",
        "20240430",
        "20240501",
        "20240502",
    ]


def test_expand_range_monthly_inclusive() -> None:
    assert ep.expand_range("2024-01", "2024-03") == ["202401", "202402", "202403"]


def test_expand_range_monthly_across_year_boundary() -> None:
    assert ep.expand_range("2023-11", "2024-02") == ["202311", "202312", "202401", "202402"]


def test_expand_range_annual_inclusive() -> None:
    assert ep.expand_range("2020", "2022") == ["2020", "2021", "2022"]


def test_expand_range_single_element() -> None:
    assert ep.expand_range("2024-05-01", "2024-05-01") == ["20240501"]


def test_expand_range_mismatched_timesteps_raises() -> None:
    with pytest.raises(ValueError, match="same timestep"):
        ep.expand_range("2024-05-01", "2024-06")


def test_expand_range_start_after_end_raises() -> None:
    with pytest.raises(ValueError, match="after end"):
        ep.expand_range("2024-05-10", "2024-05-01")


def test_expand_range_validates_ends() -> None:
    with pytest.raises(DateOutOfRange):
        ep.expand_range("1980-12-30", "1981-01-02")  # start before the daily floor


# --- the dataset segment ----------------------------------------------------------------------


def test_the_default_dataset_builds_the_an_path() -> None:
    """`an` is the modeled all-networks dataset, and what this library wants (§2)."""
    path = ep.ftp_grid_path("tmin", "20250501", res="800m", region="us")

    assert "/time_series/us/an/800m/" in path


def test_the_long_term_dataset_is_refused() -> None:
    """`lt` is a real segment in PRISM's tree and is deliberately not used here.
    Requirements §2 twice: "we want `an` ... never `lt`", the same choice as the
    web service's "do not append /lt" rule.

    It was briefly accepted, on the reasoning that refusing a valid segment made
    the library narrower than the data. That reasoning ignored a decision already
    on record — and `lt` is the long-term 800m *monthly* dataset, so pairing it
    with a daily date or 4km is a combination PRISM does not serve. Accepting it
    meant a path nothing here tests, failing as a 404 per date rather than up
    front."""
    with pytest.raises(UnknownDataset, match="lt"):
        ep.ftp_grid_path("tmin", "20250501", res="800m", region="us", dataset="lt")


def test_the_refusal_of_lt_says_it_is_a_choice_not_an_error() -> None:
    """A reader who sees `lt` in PRISM's tree and is refused it deserves to know
    the segment is real and the refusal deliberate, rather than assuming the
    library has not heard of it."""
    try:
        ep.ftp_grid_path("tmin", "20250501", dataset="lt")
    except UnknownDataset as exc:
        assert "an" in str(exc)
        assert "long-term" in str(exc) or "deliberately" in str(exc)
    else:
        raise AssertionError("lt must be refused")


def test_an_unknown_dataset_is_refused_before_any_request() -> None:
    """The only path parameter that was not validated. Element, region, resolution and date each
    raise their own typed error before a request is built; `dataset` went straight into the URL,
    so a typo became a 404 from PRISM — indistinguishable from a fault in the file tree, and
    repeated once per date across a whole range.
    """
    with pytest.raises(UnknownDataset, match="anx"):
        ep.ftp_grid_path("tmin", "20250501", res="800m", region="us", dataset="anx")


def test_the_dataset_error_names_what_is_valid() -> None:
    try:
        ep.mirror_grid_url("tmin", "20250501", dataset="AN")
    except UnknownDataset as exc:
        assert "'an'" in str(exc)
    else:
        raise AssertionError("an uppercase dataset should be refused; PRISM's segment is lowercase")
