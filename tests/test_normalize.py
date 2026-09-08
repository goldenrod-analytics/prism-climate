"""Decode a package to the data contract (design.md §2 `_normalize`, §3 the contract in code).

Pure logic against synthetic fixtures, at both resolutions and for more than one variable. The
output shape `(time, y, x)`, the nodata→NaN read (never hardcoded), units from the per-element map
(never inferred), and every provenance attribute.
"""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pytest

from prism_climate._errors import PrismClimateError, UnknownElement
from prism_climate._normalize import (
    CONTRACT_CORE,
    _require_contract,
    stack_time,
    to_dataarray,
    to_dataset,
)
from prism_climate._package import parse_package
from prism_climate.testing import NODATA, build_grid_zip, build_normals_zip

FETCH_DT = datetime(2026, 5, 2, 12, 0, tzinfo=UTC)


def _decode(
    *,
    content_sha256: str = "a" * 64,
    release_date: str | None = "2025-05-03",
    grid_count: int | None = 8,
    provisional_cutoff: str | None = "2026-01-31",
    **kwargs,
):
    zipped = build_grid_zip(**kwargs)
    pkg = parse_package(zipped.content, filename=zipped.filename)
    return to_dataarray(
        pkg,
        fetch_datetime=FETCH_DT,
        content_sha256=content_sha256,
        release_date=release_date,
        grid_count=grid_count,
        provisional_cutoff=provisional_cutoff,
    )


def test_output_shape_is_time_y_x() -> None:
    da = _decode(element="tmin", date="20250501")
    assert da.dims == ("time", "y", "x")
    assert da.sizes["time"] == 1


def test_time_coord_is_prism_date_label_unshifted() -> None:
    da = _decode(element="tmin", date="20250501")
    assert da["time"].values[0] == np.datetime64("2025-05-01")


def test_crs_present_on_coords() -> None:
    da = _decode()
    assert da.rio.crs is not None
    assert "x" in da.coords and "y" in da.coords


def test_nodata_read_from_raster_becomes_nan() -> None:
    da = _decode()  # default fixture has one -9999 cell
    assert np.isnan(da.values).sum() == 1
    assert not np.isnan(da.values).all()


def test_nodata_is_not_hardcoded_minus_9999() -> None:
    # a fixture declaring a different nodata still maps correctly — the value is read, not assumed.
    values = np.array(
        [[1.0, 2.0, 3.0, 4.0], [5.0, -8888.0, 7.0, 8.0], [9.0, 10.0, 11.0, 12.0]],
        dtype="float32",
    )
    da = _decode(values=values, nodata=-8888.0)
    assert np.isnan(da.values).sum() == 1  # the -8888 cell
    assert (da.values == -9999).sum() == 0  # -9999 is not treated as nodata here


@pytest.mark.parametrize(
    ("element", "units"),
    [
        ("ppt", "mm"),
        ("tmin", "degC"),
        ("tmax", "degC"),
        ("tmean", "degC"),
        ("tdmean", "degC"),
        ("vpdmin", "hPa"),
        ("vpdmax", "hPa"),
    ],
)
def test_units_set_from_map(element: str, units: str) -> None:
    da = _decode(element=element)
    assert da.attrs["units"] == units


def test_unknown_element_raises_no_guess() -> None:
    zipped = build_grid_zip(element="mystery")
    pkg = parse_package(zipped.content, filename=zipped.filename)
    with pytest.raises(UnknownElement):
        to_dataarray(pkg, fetch_datetime=FETCH_DT, content_sha256="a" * 64, grid_count=8)


def test_all_provenance_attrs_stamped() -> None:
    da = _decode(element="tmin", date="20250501", res="800m", dataset_type="an91/r2112")
    a = da.attrs
    assert a["units"] == "degC"
    assert a["prism_element"] == "tmin"
    assert a["prism_region"] == "us"
    assert a["prism_resolution"] == "800m"
    assert a["prism_release_date"] == "2025-05-03"
    assert a["prism_grid_count"] == 8
    assert a["prism_provisional_cutoff"] == "2026-01-31"
    assert a["prism_dataset_type"] == "an91/r2112"  # verbatim compound token
    assert a["prism_day_definition"] == "24h ending 1200Z on the labeled date"
    assert a["day_definition"] == "24h ending 1200Z on the labeled date"
    assert a["content_sha256"] == "a" * 64
    assert a["fetch_datetime"].startswith("2026-05-02T12:00:00")
    assert a["prism_climate_version"]


def test_normals_stamp_both_day_definition_names() -> None:
    """A normal takes the other branch through `to_dataarray` — different version fields,
    same day definition — so the neutral name needs its own check here rather than riding
    on the time-series test."""
    zipped = build_normals_zip(element="tmin")
    pkg = parse_package(zipped.content, filename=zipped.filename)
    da = to_dataarray(pkg, fetch_datetime=FETCH_DT, content_sha256="b" * 64)

    assert da.attrs["day_definition"] == "24h ending 1200Z on the labeled date"
    assert da.attrs["day_definition"] == da.attrs["prism_day_definition"]


def test_resolution_from_4km_token() -> None:
    da = _decode(res="4km")
    assert da.attrs["prism_resolution"] == "4km"


def test_normals_variant_attrs() -> None:
    zipped = build_normals_zip(element="tmin", normals_version="M5", normals_period="1991-2020")
    pkg = parse_package(zipped.content, filename=zipped.filename)
    da = to_dataarray(pkg, fetch_datetime=FETCH_DT, content_sha256="b" * 64)
    a = da.attrs
    assert a["prism_normals_period"] == "1991-2020"  # from the .xml <timeperd>
    assert a["prism_normals_version"] == "M5"  # from PRISM_DATASET_VERSION
    assert a["prism_dataset_type"] == "an91/r2207h, normals/9120.b"  # verbatim
    # the two re-modeling attrs do not apply to a static normal
    assert "prism_release_date" not in a
    assert "prism_grid_count" not in a
    assert "prism_provisional_cutoff" not in a


def test_stack_time_builds_a_cube_sorted_by_time() -> None:
    g1 = _decode(date="20250508")
    g2 = _decode(date="20250501")
    cube = stack_time([g1, g2])
    assert cube.dims == ("time", "y", "x")
    assert list(cube["time"].values) == [np.datetime64("2025-05-01"), np.datetime64("2025-05-08")]
    # invariant provenance stays an attr; per-date provenance rides along the time axis.
    assert cube.attrs["prism_element"] == "tmin"
    assert cube.attrs["units"] == "degC"
    assert "prism_release_date" in cube.coords


def test_stack_time_preserves_per_date_release_dates() -> None:
    da1 = _decode(date="20250501", release_date="2025-05-03", content_sha256="1" * 64)
    da2 = _decode(date="20250508", release_date="2025-05-10", grid_count=7, content_sha256="2" * 64)
    cube = stack_time([da1, da2])
    rel = dict(
        zip(
            cube["time"].values.astype("datetime64[D]").astype(str),
            cube["prism_release_date"].values,
            strict=True,
        )
    )
    assert rel["2025-05-01"] == "2025-05-03"
    assert rel["2025-05-08"] == "2025-05-10"


def test_to_dataset_multi_date_multi_variable_no_collision() -> None:
    # the case that crashed: two variables, each a multi-date cube, whose per-date provenance
    # differs. The per-date coords are variable-scoped so nothing collides on merge.
    tmin = stack_time(
        [
            _decode(
                element="tmin", date="20250501", release_date="2025-05-03", content_sha256="a" * 64
            ),
            _decode(
                element="tmin", date="20250508", release_date="2025-05-10", content_sha256="b" * 64
            ),
        ]
    )
    tmax = stack_time(
        [
            _decode(
                element="tmax", date="20250501", release_date="2025-05-04", content_sha256="c" * 64
            ),
            _decode(
                element="tmax", date="20250508", release_date="2025-05-11", content_sha256="d" * 64
            ),
        ]
    )
    ds = to_dataset([tmin, tmax])  # must not raise
    assert set(ds.data_vars) == {"tmin", "tmax"}
    assert "tmin_prism_release_date" in ds.coords
    assert "tmax_prism_release_date" in ds.coords
    assert list(ds["tmax_prism_release_date"].values) == ["2025-05-04", "2025-05-11"]


def test_to_dataset_partitions_shared_and_per_variable_attrs() -> None:
    tmin = _decode(element="tmin", date="20250501")
    tmax = _decode(element="tmax", date="20250501")
    ds = to_dataset([tmin, tmax])
    assert set(ds.data_vars) == {"tmin", "tmax"}
    # per-variable provenance lives on each member
    assert ds["tmin"].attrs["units"] == "degC"
    assert ds["tmin"].attrs["prism_element"] == "tmin"
    assert ds["tmax"].attrs["prism_element"] == "tmax"
    # shared facts live on the Dataset
    assert ds.attrs["prism_region"] == "us"
    assert ds.attrs["prism_resolution"] == "800m"
    assert ds.attrs["prism_day_definition"] == "24h ending 1200Z on the labeled date"
    assert ds.attrs["day_definition"] == "24h ending 1200Z on the labeled date"
    assert "day_definition" not in ds["tmin"].attrs  # lifted, not left on both
    assert "units" not in ds.attrs  # units differ per variable, so not a Dataset-level attr


def test_missing_nodata_maps_nothing() -> None:
    # a grid with no nodata cells decodes with no NaNs.
    values = np.arange(12, dtype="float32").reshape(3, 4)
    da = _decode(values=values, nodata=NODATA)
    assert np.isnan(da.values).sum() == 0


def test_per_date_provenance_is_a_coordinate_for_one_grid_as_for_many() -> None:
    """The property that makes the read uniform.

    A single date could hold its per-date provenance in a scalar attribute
    without collision -- there is only one value. But then *where* a consumer
    finds `prism_release_date` depends on how many dates it happened to ask
    for, and the natural uniform read raises rather than answering:

        cube.sel(time=d).coords["prism_release_date"]   # KeyError when n == 1

    That branch lands in the least-exercised path. A caller repairing one
    revised day fetches exactly one date, which is precisely when provenance
    matters most -- it is the thing being checked.
    """
    single = stack_time([_decode(date="20250501", release_date="2025-05-03")])
    several = stack_time(
        [
            _decode(date="20250501", release_date="2025-05-03", content_sha256="1" * 64),
            _decode(date="20250508", release_date="2025-05-10", content_sha256="2" * 64),
        ]
    )

    for cube in (single, several):
        assert "prism_release_date" in cube.coords
        assert "prism_release_date" not in cube.attrs
        value = cube.sel(time=np.datetime64("2025-05-01")).coords["prism_release_date"].item()
        assert value == "2025-05-03"


def test_invariant_provenance_stays_an_attribute() -> None:
    """The other half: only what varies per date is promoted. Element and units
    describe the whole cube and a time-indexed copy of one value per day would
    be noise."""
    cube = stack_time([_decode(date="20250501"), _decode(date="20250508")])

    for name in (
        "prism_element",
        "units",
        "prism_region",
        "prism_day_definition",
        "day_definition",
    ):
        assert name in cube.attrs, name
        assert name not in cube.coords, name


def test_a_single_date_cube_offers_no_attribute_to_fall_back_to() -> None:
    """Why the wrong-day answer is now unreachable.

    The `.sel` below raised before this change too — the time axis never held
    that date either way. The defect was never in `.sel`; it was that a scalar
    attribute sat *beside* it, so a consumer branching on
    `if "prism_release_date" in cube.coords` had somewhere to fall back to, and
    the fallback had no date to check against. Removing the attribute removes
    the branch: asking about a date the cube does not hold is now the only
    thing a consumer can do, and it fails.
    """
    cube = stack_time([_decode(date="20250501", release_date="2025-05-03")])

    assert "prism_release_date" not in cube.attrs  # nothing to fall back to
    with pytest.raises(KeyError):
        cube.sel(time=np.datetime64("2025-05-08"))


def test_one_date_round_trips_through_to_dataset_with_prefixed_coords() -> None:
    """A newly reachable path: promotion for `n == 1` means a single-date cube
    now reaches the variable-name prefixing in `to_dataset`, which only ever ran
    on multi-date cubes before."""
    cube = stack_time([_decode(element="tmin", date="20250501", release_date="2025-05-03")])

    ds = to_dataset([cube])

    assert "tmin_prism_release_date" in ds.coords
    assert list(ds["tmin_prism_release_date"].values) == ["2025-05-03"]


def test_two_variables_one_date_each_merge_without_collision() -> None:
    """The collision the prefixing exists to prevent, by the way in that
    promotion for `n == 1` newly opens: two single-date cubes whose per-date
    provenance differs."""
    tmin = stack_time(
        [
            _decode(
                element="tmin", date="20250501", release_date="2025-05-03", content_sha256="a" * 64
            )
        ]
    )
    tmax = stack_time(
        [
            _decode(
                element="tmax", date="20250501", release_date="2025-05-04", content_sha256="c" * 64
            )
        ]
    )

    ds = to_dataset([tmin, tmax])  # must not raise

    assert set(ds.data_vars) == {"tmin", "tmax"}
    assert list(ds["tmin_prism_release_date"].values) == ["2025-05-03"]
    assert list(ds["tmax_prism_release_date"].values) == ["2025-05-04"]


def test_the_contract_core_is_always_present_or_the_decoder_raises() -> None:
    """The core is what a consumer must read to interpret the numbers at all:
    units, because a sum computed on the wrong scale is a different number, and
    the day definition, because a sum accumulated under a 12Z-ending day and one
    accumulated under local midnight are different numbers with nothing in the
    array to tell them apart.

    Pinned against `CONTRACT_CORE` rather than a literal pair, so the list of
    core fields lives in one place.
    """
    da = _decode()

    for name in CONTRACT_CORE:
        assert da.attrs.get(name), name

    for name in CONTRACT_CORE:
        stripped = da.copy()
        stripped.attrs = {k: v for k, v in da.attrs.items() if k != name}
        with pytest.raises(PrismClimateError, match=name):
            _require_contract(stripped)


def test_an_array_without_prism_provenance_is_still_contract_valid() -> None:
    """The split made concrete. Source-specific provenance travels with the data
    and is never interpreted, so its absence cannot make an array unusable —
    which is why a metadata outage at fetch time does not block an analysis
    later, and why a consumer that never reads those fields is unaffected by
    them being missing.
    """
    da = _decode(release_date=None, grid_count=None, provisional_cutoff=None)

    assert "prism_release_date" not in da.attrs
    assert "prism_grid_count" not in da.attrs
    assert "prism_provisional_cutoff" not in da.attrs

    _require_contract(da)  # must not raise
    cube = stack_time([da])
    assert cube.attrs["units"] == "degC"
    assert cube.attrs["prism_day_definition"]
