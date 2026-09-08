"""The fixture builders as a published surface, and the marker that makes the types real.

`tests/fixtures.py` was not importable from an installed copy — the wheel ships
`src/prism_climate` and nothing else — so a downstream project testing against
this library had two options: fake at its own seam, which can drift from the
real `Destination` with nothing noticing, or commit a real PRISM grid, which the
fixtures rule forbids because PRISM's redistribution stance is unsettled.

Publishing the builders removes both. It also serves `gddkit`, which needs to
test against this library's *output* shape rather than its input.

Separately, `py.typed`: without it a type checker treats every import from this
package as `Any`, so the annotations maintained here do nothing for anyone
downstream — and accepting `datetime.date` so a wrong date fails at type-check
time buys nothing if the checker cannot see the signature.
"""

from __future__ import annotations

import inspect
from pathlib import Path

import numpy as np
import pytest

import prism_climate as pc
from prism_climate._package import parse_package
from prism_climate.testing import GridZip, build_dataarray, build_grid_zip, build_normals_zip


def test_the_module_is_reachable_from_the_installed_package() -> None:
    """The whole point: `tests/fixtures.py` was not. A test that only imported it
    from the source tree would prove nothing."""
    installed = Path(pc.__file__).parent

    assert (installed / "testing.py").exists()
    assert inspect.getmodule(build_grid_zip) is pc.testing


def test_a_package_from_the_public_builder_parses() -> None:
    """Exercised only incidentally before, by the tests that happened to use it."""
    grid = build_grid_zip(element="tmin", date="20250501", res="800m")

    pkg = parse_package(grid.content, filename=grid.filename)

    assert pkg.tif and pkg.info and pkg.fgdc_xml
    assert pkg.stations is not None
    assert len(pkg.raw_members) == 7  # the live package shape (findings §0)


def test_the_builder_returns_a_named_object_not_a_bare_tuple() -> None:
    """So it can gain a field later without breaking every caller that unpacked
    two values."""
    grid = build_grid_zip()

    assert isinstance(grid, GridZip)
    assert isinstance(grid.content, bytes)
    assert grid.filename.endswith(".zip")


@pytest.mark.parametrize(("res", "token"), [("800m", "30s"), ("4km", "25m"), ("400m", "15s")])
def test_resolution_is_spoken_the_way_the_rest_of_the_api_speaks_it(res: str, token: str) -> None:
    """The builder took `res_token="30s"` — the *filename* token — while every
    other entry point takes `res="800m"`. Fixed before publication, because
    afterwards it costs a release and a changelog entry."""
    grid = build_grid_zip(res=res)

    assert f"_{token}_" in grid.filename


def test_an_unknown_resolution_is_named() -> None:
    with pytest.raises(ValueError, match="unknown resolution"):
        build_grid_zip(res="1km")


def test_the_normals_builder_speaks_the_same_way() -> None:
    normal = build_normals_zip(res="4km")

    assert "_25m_" in normal.filename
    assert normal.filename.endswith("_avg_30y.zip")


# --- the array builder -----------------------------------------------------------------------


def test_the_array_builder_produces_a_contract_shaped_array() -> None:
    """What `gddkit` tests against, so it has to be right."""
    da = build_dataarray(element="tmin", dates=["20250501"])

    assert da.dims == ("time", "y", "x")
    assert da.attrs["units"] == "degC"
    assert da.attrs["prism_element"] == "tmin"
    assert da.attrs["prism_day_definition"] == "24h ending 1200Z on the labeled date"
    assert da.rio.crs is not None


def test_the_array_builder_promotes_provenance_the_way_the_library_does() -> None:
    """The interaction that would poison every downstream test: if the builder
    and the library disagree about where per-date provenance lives, consumers
    write their tests against a shape a real fetch never produces — worse than
    having no builder at all.

    It cannot disagree, because it is built by running synthetic packages through
    the real decoder rather than assembling an array by hand. This pins that.
    """
    one = build_dataarray(dates=["20250501"])
    several = build_dataarray(dates=["20250501", "20250502"])

    for cube in (one, several):
        assert "prism_release_date" in cube.coords
        assert "prism_release_date" not in cube.attrs
        assert cube.sel(time="2025-05-01").coords["prism_release_date"].item() == "2025-05-03"


def test_the_array_builder_stacks_several_dates() -> None:
    da = build_dataarray(dates=["20250501", "20250502", "20250503"])

    assert da.sizes["time"] == 3
    # each date gets its own grid, so the per-date hashes differ unless pinned
    assert len(set(da.coords["content_sha256"].values.tolist())) == 3


def test_the_array_builder_takes_values_you_can_assert_on() -> None:
    values = np.array([[1.0, 2.0], [3.0, 4.0]], dtype="float32")

    da = build_dataarray(dates=["20250501"], values=values)

    assert da.sizes["y"] == 2 and da.sizes["x"] == 2
    assert float(da.isel(time=0, y=0, x=0)) == 1.0


# --- the builder's content hashes ------------------------------------------------------------


def _hashes(da) -> list[str]:
    return [str(v) for v in da.coords["content_sha256"].values.tolist()]


def test_two_elements_built_for_the_same_dates_get_different_hashes() -> None:
    """The field whose *disagreement* drives what xarray does.

    A real fetch stores a separate file per element and hashes each one, so a tmin and a
    tmax never share a hash. When two arrays disagree on a coordinate that is not an index,
    arithmetic drops it and building a Dataset by hand raises. When they agree, neither
    happens — so a builder that hands back matching hashes lets a downstream test pass
    whether or not the consumer handles the case at all.
    """
    tmin = build_dataarray(element="tmin", dates=["20250501", "20250502"])
    tmax = build_dataarray(element="tmax", dates=["20250501", "20250502"])

    assert _hashes(tmin) != _hashes(tmax)
    assert not set(_hashes(tmin)) & set(_hashes(tmax))


def test_hashes_still_differ_per_date_within_one_element() -> None:
    """The other half, and the one an element-aware fix can quietly break: the raster the
    builder writes is the same default array every time, so a hash taken from the grid bytes
    alone would collide across dates as well as elements."""
    da = build_dataarray(element="tmin", dates=["20250501", "20250502", "20250503"])

    assert len(set(_hashes(da))) == 3


def test_different_values_give_different_hashes() -> None:
    """Same element, same date, different numbers. A real fetch would hash two different
    files here, so the builder does too."""
    a = build_dataarray(dates=["20250501"], values=np.array([[1.0, 2.0]], dtype="float32"))
    b = build_dataarray(dates=["20250501"], values=np.array([[3.0, 4.0]], dtype="float32"))

    assert _hashes(a) != _hashes(b)


def test_the_same_arguments_give_the_same_hashes() -> None:
    """Deterministic, so a test that wants to assert on a hash can."""
    assert _hashes(build_dataarray(element="tmax", dates=["20250501", "20250502"])) == _hashes(
        build_dataarray(element="tmax", dates=["20250501", "20250502"])
    )


def test_an_explicit_hash_still_overrides_and_lands_on_every_date() -> None:
    da = build_dataarray(element="tmin", dates=["20250501", "20250502"], content_sha256="f" * 64)

    assert _hashes(da) == ["f" * 64, "f" * 64]


# --- py.typed --------------------------------------------------------------------------------


def test_the_typed_marker_ships_with_the_package() -> None:
    """PEP 561. Without it a downstream type checker treats every import from
    here as `Any`, so `mypy --strict` passing in CI does nothing for anyone else
    — and the marker existing in the repo but not in the wheel is the failure
    that would go unnoticed, so this checks the *installed* copy."""
    assert (Path(pc.__file__).parent / "py.typed").exists()
